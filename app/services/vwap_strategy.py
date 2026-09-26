"""VWAP strategy: signal TIMING runs on the current NIFTY future's candles
across TWO timeframes (STRATEGY_BIAS_TIMEFRAME for the higher-timeframe bias,
STRATEGY_ENTRY_TIMEFRAME for the actual pullback/rejection/breakout entry
trigger - same bias/entry split app.services.smc_strategy already uses), but
what's actually bought/sold is a current-week NIFTY OPTION selected by delta
(app.services.options_selector) - a CALL for a LONG signal, a PUT for a
SHORT signal, always BUY-to-open (never writing/selling naked options). Once
a position is open, EVERYTHING about its exit (stop, target, trailing stop)
runs on the OPTION'S OWN premium, not the underlying future's price - a
bought option is always "long premium" regardless of which direction the
signal was, so there's a single universal exit shape with no LONG/SHORT
branching: stop is the option's own most recent CONFIRMED swing low up to
entry (capped at STRATEGY_MAX_STOPLOSS_PCT of entry premium - a percentage,
not a flat points value, so risk stays consistent across trades regardless
of which option's premium level got selected - see
compute_premium_stop_loss/compute_confirmed_swing_low), target
STRATEGY_TARGET_RR_RATIO times that risk above it, and once profit reaches
STRATEGY_TRAIL_TRIGGER_R times that risk,
the stop instead trails the option's own most recent CONFIRMED swing low
since entry (ratcheting up only, never down) - see
_is_trailing_active/compute_swing_low_trailing_stop. The fixed target stops
applying once trailing engages. The underlying-based stop_loss/target that
detect_signals() still computes (rejection candle's extreme +/- buffer) is
kept purely for the future chart's dashed-line display - it no longer
governs any actual exit decision.

Pattern - a confluence of independent checks, all required:
1. Bias (on the bias timeframe): price closing above BOTH VWAP and
   SMA(STRATEGY_SMA_PERIOD) -> LONG bias; below both -> SHORT bias; anything
   else (the two disagree) -> no bias, nothing else below matters.
2. Sentiment (advisory, not a gate): the market-wide PCR/A-D bias
   (app.services.market_bias) is computed and logged alongside the entry for
   reference - it doesn't decide whether the trade happens, matching the
   2026-07-08 decision to stop letting PCR block real signals.
3. Entry timing (on the entry timeframe, only once bias is active): wait for
   a pullback candle whose range touches back into the [SMA, VWAP] zone and
   then CLOSES back outside it in the bias direction (green for LONG, red
   for SHORT) on above-average volume - a "rejection candle" - then enter the
   instant a later candle's close breaks that rejection candle's own
   high (LONG) or low (SHORT). A pending rejection candle is abandoned if the
   bias flips before the breakout confirms (the setup no longer has
   confluence behind it) - see detect_signals for the exact state machine.

detect_signals()/compute_vwap_series()/compute_sma_series() are pure
functions - no Kite, no I/O - so the pattern logic itself is fully
unit-testable against constructed candle sequences. Everything below that
talks to Kite/Firestore/the order bot is orchestration around those.

Safety properties enforced here (on top of order_service's own limits):
- Entry detection only runs when strategy_settings.enabled is true.
- Position management (stop-loss/EOD square-off) runs unconditionally
  whenever any position is open, regardless of the enabled flag - disabling
  new entries must never mean an already-open real position goes unmonitored.
- Multiple positions can be open at the same time (no longer capped at one) -
  each is tracked and closed independently against its own stop-loss/target.
- At most STRATEGY_MAX_TRADES_PER_DAY entries per day, combined across both
  directions and across however many positions are concurrently open.
- The same historical signal is never acted on twice, even across a restart,
  because the dedup marker is stored in Firestore rather than memory.
- If no strike in the current chain falls in the target delta band, the
  signal is logged as skipped rather than falling back to some other strike.
"""
import asyncio
import datetime
import logging
import time
import uuid

from kiteconnect.exceptions import KiteException

from app import ist_time, kite_client, state_store
from app.config import (
    MAX_FUTURES_LOTS_PER_TRADE,
    RISK_CONTROL_DAILY_LOSS_LIMIT_PCT,
    SIGNAL_MAX_STALENESS_MINUTES,
    STRATEGY_CLOSE_GRACE_PERIOD_SECONDS,
    STRATEGY_DELTA_MAX,
    STRATEGY_DELTA_MIN,
    STRATEGY_ENTRY_WINDOW_END,
    STRATEGY_ENTRY_WINDOW_START,
    STRATEGY_EOD_SQUAREOFF_TIME,
    STRATEGY_LOOP_SECONDS,
    STRATEGY_LOTS_PER_TRADE,
    STRATEGY_MAX_CLOSE_ATTEMPTS,
    STRATEGY_MAX_STOPLOSS_PCT,
    STRATEGY_MAX_STOPLOSS_POINTS,
    STRATEGY_MAX_VWAP_DISTANCE_POINTS,
    STRATEGY_PREMIUM_MAX,
    STRATEGY_PREMIUM_SWING_BUFFER_POINTS,
    STRATEGY_REQUIRE_SLOPE,
    STRATEGY_RISK_PCT,
    STRATEGY_SLOPE_LOOKBACK_CANDLES,
    STRATEGY_SLOPE_MIN_POINTS,
    STRATEGY_SMA_PERIOD,
    STRATEGY_STOPLOSS_BUFFER_POINTS,
    STRATEGY_STRONG_TREND_ADX,
    STRATEGY_TARGET_RR_RATIO,
    STRATEGY_TRAIL_TRIGGER_R,
    STRATEGY_VOLUME_AVG_WINDOW,
    STRATEGY_VOLUME_SURGE_MULTIPLIER,
    STRATEGY_VOLUME_SURGE_WINDOW_CANDLES,
    TREND_ADX_LOOKBACK_DAYS,
)
from app.services import indicators, instruments, market_bias, market_data, options_selector, order_service, risk_control
from app.services.order_fill import cancel_order_safe, order_filled, wait_for_entry_fill

logger = logging.getLogger(__name__)

# Shared with app.services.backtest, which runs the same pattern logic
# against historical data.
KITE_INTERVAL_BY_TIMEFRAME = {
    "1m": "minute", "3m": "3minute", "5m": "5minute", "15m": "15minute", "30m": "30minute", "1h": "60minute",
}


def compute_vwap_series(candles: list[dict]) -> list[float]:
    """True volume-weighted average when the series has real volume (the
    live strategy's future contract does). NSE index instruments (used by
    the backtest) report zero volume - indices aren't directly traded, only
    their derivatives are - so falling back to per-candle close there would
    make VWAP silently identical to price every tick, and no crossover could
    ever be detected. When the whole series has no real volume, this falls
    back to an equal-weighted running average (a TWAP) instead, which still
    produces a meaningful reference line. Flag this to the user wherever
    backtest results are shown - it's an approximation, not true VWAP."""
    has_volume = any(c.get("volume", 0) > 0 for c in candles)

    cum_pv = 0.0
    cum_weight = 0.0
    vwaps = []
    for c in candles:
        typical = (c["high"] + c["low"] + c["close"]) / 3
        weight = c["volume"] if has_volume else 1
        cum_pv += typical * weight
        cum_weight += weight
        vwaps.append(cum_pv / cum_weight if cum_weight else c["close"])
    return vwaps


def compute_sma_series(candles: list[dict], period: int = STRATEGY_SMA_PERIOD) -> list[float]:
    """Simple moving average of closes over the trailing `period` candles -
    for the first `period`-1 candles of the day, averages over however many
    are available so far rather than requiring a full window before SMA can
    be used at all (same convention as compute_volume_average_series)."""
    closes = [c["close"] for c in candles]
    smas = []
    for i in range(len(closes)):
        window = closes[max(0, i - period + 1):i + 1]
        smas.append(sum(window) / len(window))
    return smas


def compute_volume_average_series(candles: list[dict], window: int = STRATEGY_VOLUME_AVG_WINDOW) -> list[float]:
    """Rolling average volume over the trailing `window` candles - for the
    first `window` candles of the day, averages over however many are
    available so far rather than requiring a full window before the volume
    filter can apply at all."""
    volumes = [c.get("volume", 0) for c in candles]
    averages = []
    for i in range(len(volumes)):
        window_slice = volumes[max(0, i - window + 1):i + 1]
        averages.append(sum(window_slice) / len(window_slice))
    return averages


def _recent_volume_sum(candles: list[dict], i: int, window: int) -> float:
    """Sum of volume over the trailing `window` candles ending at index i
    (inclusive) - backward-looking only (no data past i), so this is safe
    to use for a same-tick decision without look-ahead bias. Used by
    detect_signals' volume-surge check to judge conviction over a short
    span of candles rather than a single one in isolation - NIFTY futures
    volume is naturally lumpy minute-to-minute, so one quiet candle
    shouldn't by itself veto an otherwise-real setup."""
    start = max(0, i - window + 1)
    return sum(c.get("volume", 0) for c in candles[start:i + 1])


def compute_slope_series(values: list[float], lookback: int) -> list[float | None]:
    """Point change from `lookback` candles ago to now, for each index -
    None wherever there isn't yet `lookback` candles of history. Used to
    tell whether a line (VWAP/SMA) is actually TRENDING, not just currently
    sitting on one side of price - a flat or barely-moving line above price
    is a much weaker bias than one that's genuinely climbing."""
    result = []
    for i in range(len(values)):
        result.append(values[i] - values[i - lookback] if i >= lookback else None)
    return result


def compute_bias_series(
    bias_candles: list[dict], sma_period: int = STRATEGY_SMA_PERIOD,
    require_slope: bool = False, slope_lookback_candles: int = 3, slope_min_points: float = 1.0,
) -> list[str | None]:
    """Per-bias-candle direction: "LONG" when the candle closes above BOTH
    VWAP and SMA(sma_period), "SHORT" when below both, None when they
    disagree (price sits between the two levels - no clean bias).

    require_slope (default False, i.e. current live behavior unchanged):
    additionally requires VWAP AND SMA to both be sloping in the bias's own
    direction - risen by at least slope_min_points over the trailing
    slope_lookback_candles for LONG, fallen by at least that much for SHORT
    (see compute_slope_series) - otherwise the bias collapses to None, same
    as when price doesn't clear both lines at all. Filters out the case
    where price already sits above/below both lines but they're flat or
    still catching up, not confirming a real trend. Backtest-only for now,
    not wired into the live entry path - see detect_signals'
    confirm_breakout_candles for the same "prove it out before deploying"
    posture."""
    vwaps = compute_vwap_series(bias_candles)
    smas = compute_sma_series(bias_candles, period=sma_period)
    vwap_slopes = compute_slope_series(vwaps, slope_lookback_candles) if require_slope else None
    sma_slopes = compute_slope_series(smas, slope_lookback_candles) if require_slope else None

    biases = []
    for i, c in enumerate(bias_candles):
        vwap, sma, close = vwaps[i], smas[i], c["close"]
        if close > vwap and close > sma:
            direction = "LONG"
        elif close < vwap and close < sma:
            direction = "SHORT"
        else:
            direction = None

        if direction is not None and require_slope:
            vwap_slope, sma_slope = vwap_slopes[i], sma_slopes[i]
            if vwap_slope is None or sma_slope is None:
                direction = None
            elif direction == "LONG" and not (vwap_slope >= slope_min_points and sma_slope >= slope_min_points):
                direction = None
            elif direction == "SHORT" and not (vwap_slope <= -slope_min_points and sma_slope <= -slope_min_points):
                direction = None

        biases.append(direction)
    return biases


def _in_entry_window(candle_date, start: str, end: str) -> bool:
    hh_mm = candle_date.strftime("%H:%M")
    return start <= hh_mm <= end


def is_signal_stale(signal_date, max_age_minutes: float = SIGNAL_MAX_STALENESS_MINUTES) -> bool:
    """True once a detected signal is older than max_age_minutes relative to
    right now - see config.SIGNAL_MAX_STALENESS_MINUTES for the real
    incident this guards against (a signal that survived an auto-pause delay
    and got acted on hours after the setup that justified it, into a market
    that had already moved on). signal_date carries a fixed IST offset (as
    Kite candle dates do); ist_time.now_ist() is naive IST - stripped to
    naive before subtracting, same convention as the rest of this module."""
    now = ist_time.now_ist()
    naive_signal_date = signal_date.replace(tzinfo=None) if signal_date.tzinfo else signal_date
    age_minutes = (now - naive_signal_date).total_seconds() / 60
    return age_minutes > max_age_minutes


def _apply_max_stoploss(direction: str, entry_price: float, stop_loss: float, max_stoploss_points: float):
    """Tightens (never widens) the stop so entry-to-stop is at most
    max_stoploss_points, in case the rejection candle's own extreme came in
    wider than that. Returns (stop_loss, risk)."""
    if direction == "LONG":
        risk = entry_price - stop_loss
        if risk > max_stoploss_points:
            return entry_price - max_stoploss_points, max_stoploss_points
        return stop_loss, risk

    risk = stop_loss - entry_price
    if risk > max_stoploss_points:
        return entry_price + max_stoploss_points, max_stoploss_points
    return stop_loss, risk


def _confirmed_swing_lows(candles: list[dict]) -> list[float]:
    """Every CONFIRMED swing low among `candles`, in order - a candle whose
    low sits below both its immediate neighbors' lows. A swing low only
    counts once "confirmed" (the candle after it has already closed), so the
    latest candle in the list can never itself confirm one yet - this is
    what keeps every caller free of look-ahead bias, whether walking forward
    in the backtest (candles up to "now" in the simulation) or live (candles
    up to the real now). Shared by compute_confirmed_swing_low (the INITIAL
    stop's anchor) and compute_swing_low_trailing_stop (the ratchet once a
    trade is in profit) - same definition, two different uses."""
    return [
        candles[i]["low"]
        for i in range(1, len(candles) - 1)
        if candles[i]["low"] < candles[i - 1]["low"] and candles[i]["low"] < candles[i + 1]["low"]
    ]


def compute_confirmed_swing_low(candles: list[dict]) -> float | None:
    """The most recent CONFIRMED swing low among `candles` (see
    _confirmed_swing_lows) - used as the INITIAL stop's anchor instead of
    the prior simple "lowest low so far today", which could be set by a
    single noisy wick rather than an actual structural pivot. None if no
    swing low has confirmed yet (e.g. very early in the day) - callers fall
    back to the simple running low in that case."""
    lows = _confirmed_swing_lows(candles)
    return lows[-1] if lows else None


def compute_premium_stop_loss(
    entry_premium: float, swing_low: float | None, max_stoploss_points: float,
    swing_buffer_points: float = STRATEGY_PREMIUM_SWING_BUFFER_POINTS,
) -> float:
    """The option's own stop, in premium terms: swing_buffer_points BELOW
    its own confirmed swing low up to entry (see compute_confirmed_swing_low)
    - not exactly AT the swing low, which a candle merely touching (without
    truly breaking) that level would still trigger - but never more than
    max_stoploss_points below entry, tightened up to that cap if the
    buffered swing low sits further away. Falls back to the flat cap
    outright if there's no swing low data at all (e.g. this is the very
    first candle of the day). A bought option (CE or PE) is always long
    premium once held, so there's no direction branching here - unlike
    _apply_max_stoploss, which is a different, underlying-based calculation
    used only for detect_signals()'s chart-display stop."""
    capped = entry_premium - max_stoploss_points
    if swing_low is None:
        return capped
    return max(swing_low - swing_buffer_points, capped)


def compute_premium_spike_ratio(
    option_candles_before_entry: list[dict], entry_premium: float, window_minutes: int = 10
) -> float | None:
    """entry_premium relative to the option's own trailing window_minutes
    average close, right before entry (excluding the final candle, which
    may already reflect the entry fill itself) - a value well above 1.0
    means the option was bought at a locally spiked price, independent of
    whether the underlying's own breakout was genuine. Logged (not gated)
    on every entry for now, purely for building a real dataset - see the
    2026-07-17 ORB incident (spike_ratio 1.55, a real loss bought right at
    the peak of a premium spike that had nothing to do with the underlying,
    which kept climbing fine) for the motivating case. Not yet enough real
    trades to set a gating threshold with confidence. None if there isn't
    enough pre-entry history to judge against."""
    if len(option_candles_before_entry) < 2:
        return None
    pre_entry = option_candles_before_entry[:-1]
    cutoff = option_candles_before_entry[-1]["date"] - datetime.timedelta(minutes=window_minutes)
    window_candles = [c for c in pre_entry if c["date"] >= cutoff]
    if not window_candles:
        return None
    avg = sum(c["close"] for c in window_candles) / len(window_candles)
    return entry_premium / avg if avg else None


def compute_swing_low_trailing_stop(current_stop: float, candles: list[dict]) -> float:
    """Ratchets a trailing stop up to the option's own most recent CONFIRMED
    swing low among `candles` (see _confirmed_swing_lows). Never moves the
    stop down: if no new, higher confirmed swing low has formed since
    current_stop was last set, current_stop is returned unchanged."""
    confirmed_swing_lows = _confirmed_swing_lows(candles)
    if not confirmed_swing_lows:
        return current_stop
    return max(current_stop, confirmed_swing_lows[-1])


def _confirmed_swing_highs(candles: list[dict]) -> list[float]:
    """Every CONFIRMED swing high among `candles`, in order - a candle whose
    high sits above both its immediate neighbors' highs. Mirrors
    _confirmed_swing_lows exactly (same "confirmed once the next candle has
    closed" definition, same look-ahead-free guarantee) - needed for
    strategies that can hold a real SHORT position directly (future_strategy),
    unlike every option-buying strategy here which is always long premium and
    so only ever needs a trailing floor, never a trailing ceiling."""
    return [
        candles[i]["high"]
        for i in range(1, len(candles) - 1)
        if candles[i]["high"] > candles[i - 1]["high"] and candles[i]["high"] > candles[i + 1]["high"]
    ]


def compute_confirmed_swing_high(candles: list[dict]) -> float | None:
    """The most recent CONFIRMED swing high among `candles` - the SHORT-side
    mirror of compute_confirmed_swing_low. None if no swing high has
    confirmed yet."""
    highs = _confirmed_swing_highs(candles)
    return highs[-1] if highs else None


def compute_swing_high_trailing_stop(current_stop: float, candles: list[dict]) -> float:
    """Ratchets a SHORT position's trailing stop DOWN to the most recent
    CONFIRMED swing high among `candles` - the mirror of
    compute_swing_low_trailing_stop for a real short position (price falling
    further in the short's favor should tighten the stop downward, never
    loosen it back up)."""
    confirmed_swing_highs = _confirmed_swing_highs(candles)
    if not confirmed_swing_highs:
        return current_stop
    return min(current_stop, confirmed_swing_highs[-1])


def detect_signals(
    bias_candles: list[dict],
    entry_candles: list[dict],
    stoploss_buffer: float = STRATEGY_STOPLOSS_BUFFER_POINTS,
    target_rr: float = STRATEGY_TARGET_RR_RATIO,
    volume_surge_multiplier: float = STRATEGY_VOLUME_SURGE_MULTIPLIER,
    sma_period: int = STRATEGY_SMA_PERIOD,
    entry_window_start: str = STRATEGY_ENTRY_WINDOW_START,
    entry_window_end: str = STRATEGY_ENTRY_WINDOW_END,
    max_stoploss_points: float = STRATEGY_MAX_STOPLOSS_POINTS,
    max_vwap_distance_points: float = STRATEGY_MAX_VWAP_DISTANCE_POINTS,
    strong_trend_adx: float = STRATEGY_STRONG_TREND_ADX,
    volume_surge_window_candles: int = STRATEGY_VOLUME_SURGE_WINDOW_CANDLES,
    volume_avg_window: int = STRATEGY_VOLUME_AVG_WINDOW,
    confirm_breakout_candles: int = 1,
    require_slope: bool = False,
    slope_lookback_candles: int = 3,
    slope_min_points: float = 1.0,
) -> list[dict]:
    """Returns every LONG/SHORT signal found across entry_candles, in order.
    Callers care only about the last one (relative to what's already been
    processed) - the full sequence is recomputed each time since it's cheap,
    not because every past signal matters to the caller.

    Two-stage pipeline:
    1. Bias (bias_candles, see compute_bias_series): LONG when a bias candle
       closes above both VWAP and SMA(sma_period), SHORT when below both,
       None otherwise. The bias in effect for a given entry candle is
       whichever bias candle most recently closed at or before it - bias
       only updates at bias-candle boundaries, not every entry candle.
    2. Entry (entry_candles, only while a bias is active): a "rejection
       candle" is one whose range touches back into the [min(VWAP,SMA),
       max(VWAP,SMA)] zone (low reaches into it for LONG, high for SHORT)
       but CLOSES back outside the zone in the bias direction (green/above
       for LONG, red/below for SHORT) on volume_surge_multiplier times the
       entry timeframe's own rolling average volume (over volume_avg_window
       trailing candles - kept short deliberately, since NIFTY's intraday
       volume genuinely declines through the morning and a long trailing
       average lags well above the CURRENT level for most of that decline,
       wrongly reading normal late-morning volume as "quiet"), summed over
       the trailing volume_surge_window_candles candles (the rejection
       candle itself plus the ones just before it, see _recent_volume_sum)
       rather than judging conviction off that one candle alone - volume is
       naturally lumpy minute-to-minute, so a single quiet candle shouldn't
       by itself veto an otherwise-real rejection. Once a rejection
       candle is pending, the signal fires the instant a later candle's
       CLOSE breaks that rejection candle's own high (LONG) or low (SHORT).
       A pending rejection is dropped (never fires) if the bias flips away
       from its direction before the breakout confirms - the confluence
       supporting it no longer holds. The breakout is also dropped (not just
       delayed) if it confirms more than max_vwap_distance_points away from
       VWAP at that moment, in EITHER direction - VWAP anchors to the whole
       day from market open, so it lags far behind price on a day that
       gapped/ran hard from the open, and every real live entry so far has
       fired 39-71 points from VWAP and lost (see config.
       STRATEGY_MAX_VWAP_DISTANCE_POINTS) - this is buying/selling into a
       move that's already run, not a fresh reversal off VWAP. EXCEPTION: if
       the bias-timeframe ADX at that exact moment is already >=
       strong_trend_adx, the distance check is skipped entirely - a
       genuinely strong, sustained trend explains why price has drifted far
       from VWAP on its own (checked against real trades: a loser at ADX 23,
       two winners at ADX 45/52 - see config.STRATEGY_STRONG_TREND_ADX).

    stop_loss is the rejection candle's own low (LONG) or high (SHORT) minus/
    plus stoploss_buffer, tightened to at most max_stoploss_points from entry
    (see _apply_max_stoploss) - on the underlying's own price scale, for the
    future chart's dashed-line display only; the actual position's exit runs
    entirely on the option's own premium (see compute_premium_stop_loss).
    target is entry +/- target_rr times that same stop distance.

    confirm_breakout_candles (default 1, i.e. current live behavior
    unchanged): how many CONSECUTIVE candles must close beyond the
    breakout_level before the signal actually fires, instead of firing the
    instant the first one does. Real incident motivating this (2026-07-23):
    an 11:29 SHORT fired on a single close below the rejection candle's low,
    immediately reclaimed the very next candle, then chopped/ran the wrong
    way for 30 minutes before the underlying actually reversed - a stricter
    requirement, that the break itself hold for another candle, would have
    skipped that whipsaw. If a candle fails to hold beyond the level before
    the count is reached, the confirmation count resets to 0 (still
    watching the SAME breakout_level, not abandoned) rather than the whole
    pending setup being dropped - only a bias flip or the existing near-VWAP/
    strong-trend check drops it outright. Backtest-only for now, not wired
    into the live entry path - see options_selector.select_strike_from_prices's
    prefer_highest_gamma for the same "prove it out before deploying"
    posture.

    require_slope/slope_lookback_candles/slope_min_points (default off, i.e.
    current live behavior unchanged): passed straight through to
    compute_bias_series - see its own docstring. Also backtest-only for now."""
    biases = compute_bias_series(
        bias_candles, sma_period=sma_period,
        require_slope=require_slope, slope_lookback_candles=slope_lookback_candles, slope_min_points=slope_min_points,
    )
    bias_vwaps = compute_vwap_series(bias_candles)
    bias_smas = compute_sma_series(bias_candles, period=sma_period)
    # Per-bias-candle ADX (not the single "right now" value market_regime's
    # live gate uses) - needed here since a single detect_signals() call can
    # return several signals across a whole day/backtest, each at its own
    # moment, and the strong-trend exception below must judge each on the
    # ADX AS OF THAT SIGNAL, not today's latest reading.
    bias_adx = indicators.compute_adx(bias_candles, period=14)
    entry_volume_averages = compute_volume_average_series(entry_candles, window=volume_avg_window)

    signals = []
    pending = None  # {"direction", "breakout_level", "stop_level"}
    bias_idx = -1
    current_bias = current_vwap = current_sma = current_adx = None

    for i, candle in enumerate(entry_candles):
        while bias_idx + 1 < len(bias_candles) and bias_candles[bias_idx + 1]["date"] <= candle["date"]:
            bias_idx += 1
            current_bias = biases[bias_idx]
            current_vwap = bias_vwaps[bias_idx]
            current_sma = bias_smas[bias_idx]
            current_adx = bias_adx[bias_idx]

        if pending is not None and current_bias != pending["direction"]:
            pending = None  # bias flipped before the breakout confirmed - abandon it

        in_window = _in_entry_window(candle["date"], entry_window_start, entry_window_end)

        if pending is not None:
            close = candle["close"]
            broke_out = (
                close > pending["breakout_level"] if pending["direction"] == "LONG"
                else close < pending["breakout_level"]
            )
            if broke_out:
                pending["confirm_count"] = pending.get("confirm_count", 0) + 1
                if pending["confirm_count"] < confirm_breakout_candles:
                    continue  # holding so far, but not for long enough yet
                near_vwap = abs(close - current_vwap) <= max_vwap_distance_points
                strong_trend = current_adx >= strong_trend_adx
                if not near_vwap and not strong_trend:
                    # Already run too far from VWAP by the time the breakout
                    # confirmed, and not a strong enough trend to explain why
                    # - waiting longer only widens the distance further in
                    # the same direction, it won't fix it. Drop this attempt
                    # entirely rather than keep waiting on it.
                    pending = None
                elif in_window:
                    direction = pending["direction"]
                    stop_loss, risk = _apply_max_stoploss(direction, close, pending["stop_level"], max_stoploss_points)
                    target = close + target_rr * risk if direction == "LONG" else close - target_rr * risk
                    signals.append({
                        "date": candle["date"], "direction": direction, "entry_price": close,
                        "stop_loss": stop_loss, "target": target,
                        "criteria": {
                            "bias": True, "rejection_candle": True,
                            "volume_surge": pending["volume_ok"], "breakout": True, "entry_window": in_window,
                            "near_vwap": near_vwap, "strong_trend": strong_trend,
                        },
                    })
                    pending = None
            else:
                pending["confirm_count"] = 0  # failed to hold - keep watching the same level
            continue

        if current_bias is None or current_vwap is None:
            continue

        vol_avg = entry_volume_averages[i]
        effective_window = min(volume_surge_window_candles, i + 1)
        recent_volume = _recent_volume_sum(entry_candles, i, volume_surge_window_candles)
        volume_ok = vol_avg <= 0 or recent_volume >= volume_surge_multiplier * vol_avg * effective_window
        zone_low, zone_high = min(current_vwap, current_sma), max(current_vwap, current_sma)

        if current_bias == "LONG":
            touched = candle["low"] <= zone_high
            rejects = candle["close"] > zone_high and candle["close"] > candle["open"]
            if touched and rejects and volume_ok:
                pending = {
                    "direction": "LONG", "breakout_level": candle["high"],
                    "stop_level": candle["low"] - stoploss_buffer, "volume_ok": volume_ok,
                }
        else:  # SHORT
            touched = candle["high"] >= zone_low
            rejects = candle["close"] < zone_low and candle["close"] < candle["open"]
            if touched and rejects and volume_ok:
                pending = {
                    "direction": "SHORT", "breakout_level": candle["low"],
                    "stop_level": candle["high"] + stoploss_buffer, "volume_ok": volume_ok,
                }

    return signals


def compute_signal_funnel(
    bias_candles: list[dict],
    entry_candles: list[dict],
    volume_surge_multiplier: float = STRATEGY_VOLUME_SURGE_MULTIPLIER,
    sma_period: int = STRATEGY_SMA_PERIOD,
    entry_window_start: str = STRATEGY_ENTRY_WINDOW_START,
    entry_window_end: str = STRATEGY_ENTRY_WINDOW_END,
    max_vwap_distance_points: float = STRATEGY_MAX_VWAP_DISTANCE_POINTS,
    strong_trend_adx: float = STRATEGY_STRONG_TREND_ADX,
    volume_surge_window_candles: int = STRATEGY_VOLUME_SURGE_WINDOW_CANDLES,
    volume_avg_window: int = STRATEGY_VOLUME_AVG_WINDOW,
    require_slope: bool = False,
    slope_lookback_candles: int = 3,
    slope_min_points: float = 1.0,
) -> dict:
    """Deliberately a SEPARATE state-machine walk from detect_signals, not a
    shared helper the two call into - detect_signals is on the live order
    path and stays untouched/simple; this is a read-only diagnostic that
    mirrors its exact same rules (same touch/reject/volume/breakout/distance
    checks, same constants) just to also count what happened at each stage,
    for a real 2026-07-21 question: "there was a 145-point range, why didn't
    anything fire?" - a plain 0-signals answer doesn't say whether nothing
    ever got close, or several setups formed and got filtered right before
    firing. Returns how many times price: touched the VWAP/SMA zone,
    formed a real reject candle among those touches, failed the volume
    filter among those rejects, became a genuine pending breakout, then
    either got dropped (bias flipped away / broke out too far from VWAP) or
    fired for real.

    require_slope/slope_lookback_candles/slope_min_points: same meaning and
    defaults as detect_signals' own (see compute_bias_series) - passed
    through so the funnel diagnostic reflects the same bias rule being
    tested, not always the live default."""
    biases = compute_bias_series(
        bias_candles, sma_period=sma_period,
        require_slope=require_slope, slope_lookback_candles=slope_lookback_candles, slope_min_points=slope_min_points,
    )
    bias_vwaps = compute_vwap_series(bias_candles)
    bias_smas = compute_sma_series(bias_candles, period=sma_period)
    bias_adx = indicators.compute_adx(bias_candles, period=14)
    entry_volume_averages = compute_volume_average_series(entry_candles, window=volume_avg_window)

    counts = {
        "touches": 0, "rejects": 0, "volume_fails": 0, "pending_formed": 0,
        "dropped_bias_flip": 0, "dropped_distance": 0, "confirmed": 0,
    }
    pending = None
    bias_idx = -1
    current_bias = current_vwap = current_sma = current_adx = None

    for i, candle in enumerate(entry_candles):
        while bias_idx + 1 < len(bias_candles) and bias_candles[bias_idx + 1]["date"] <= candle["date"]:
            bias_idx += 1
            current_bias = biases[bias_idx]
            current_vwap = bias_vwaps[bias_idx]
            current_sma = bias_smas[bias_idx]
            current_adx = bias_adx[bias_idx]

        if pending is not None and current_bias != pending["direction"]:
            pending = None
            counts["dropped_bias_flip"] += 1

        in_window = _in_entry_window(candle["date"], entry_window_start, entry_window_end)

        if pending is not None:
            close = candle["close"]
            broke_out = (
                close > pending["breakout_level"] if pending["direction"] == "LONG"
                else close < pending["breakout_level"]
            )
            if broke_out:
                near_vwap = abs(close - current_vwap) <= max_vwap_distance_points
                strong_trend = current_adx >= strong_trend_adx
                if not near_vwap and not strong_trend:
                    counts["dropped_distance"] += 1
                    pending = None
                elif in_window:
                    counts["confirmed"] += 1
                    pending = None
            continue

        if current_bias is None or current_vwap is None:
            continue

        vol_avg = entry_volume_averages[i]
        effective_window = min(volume_surge_window_candles, i + 1)
        recent_volume = _recent_volume_sum(entry_candles, i, volume_surge_window_candles)
        volume_ok = vol_avg <= 0 or recent_volume >= volume_surge_multiplier * vol_avg * effective_window
        zone_low, zone_high = min(current_vwap, current_sma), max(current_vwap, current_sma)

        if current_bias == "LONG":
            touched = candle["low"] <= zone_high
            rejects = candle["close"] > zone_high and candle["close"] > candle["open"]
        else:  # SHORT
            touched = candle["high"] >= zone_low
            rejects = candle["close"] < zone_low and candle["close"] < candle["open"]

        if not touched:
            continue
        counts["touches"] += 1
        if not rejects:
            continue
        counts["rejects"] += 1
        if not volume_ok:
            counts["volume_fails"] += 1
            continue
        counts["pending_formed"] += 1
        pending = {
            "direction": current_bias,
            "breakout_level": candle["high"] if current_bias == "LONG" else candle["low"],
        }

    return counts


# VWAP, ORB, and SMC each independently call this - both from their own
# background loop (every *_LOOP_SECONDS) AND from their /chart endpoint
# (polled by the browser every ~30s), and SMC needs it twice (bias+entry
# timeframe). Without caching, that's up to 7 real kite.historical_data()
# calls in any given ~20s window, all fetching the SAME instrument's candles
# for the same day - a real, growing latency cost as more strategies were
# added this session. Cached for TODAY_CANDLES_CACHE_TTL_SECONDS per
# (instrument_token, timeframe) - keyed on the instrument too, not just the
# timeframe, since VWAP/ORB fetch the NIFTY future while SMC fetches the
# NIFTY index (see smc_strategy._tick) and could otherwise collide on the
# same timeframe key (e.g. both using "5m") and silently serve each other's
# candles. A few seconds of staleness is immaterial at 3m-1h candle
# granularity for live trading decisions.
TODAY_CANDLES_CACHE_TTL_SECONDS = 10
_today_candles_cache: dict = {}  # (instrument_token, timeframe) -> {"candles": [...], "fetched_at": float}


def fetch_today_candles(kite, instrument: dict, timeframe: str) -> list[dict]:
    # Before today's market open (00:00-09:15 IST), market_open_today_ist()
    # is still in the future relative to now_ist() - Kite's historical_data
    # rejects that outright ("from date cannot be after to date"), and every
    # strategy's tick loop runs 24/7 with no market-hours gate of its own,
    # so this fired on every single tick all night, every night (confirmed:
    # 17,000+ times over one 25-hour stretch). There are genuinely no
    # candles for "today" yet at that hour anyway, so short-circuit to an
    # empty list instead of making Kite reject a real request for one.
    if ist_time.before_market_open_today():
        return []

    cache_key = (instrument["instrument_token"], timeframe)
    cached = _today_candles_cache.get(cache_key)
    if cached and time.time() - cached["fetched_at"] < TODAY_CANDLES_CACHE_TTL_SECONDS:
        return cached["candles"]

    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "5minute")
    candles = kite.historical_data(
        instrument["instrument_token"], ist_time.market_open_today_ist(), ist_time.now_ist(), interval
    )
    _today_candles_cache[cache_key] = {"candles": candles, "fetched_at": time.time()}
    return candles


def fetch_recent_candles(
    kite, instrument: dict, timeframe: str, lookback_days: int = TREND_ADX_LOOKBACK_DAYS
) -> list[dict]:
    """Same candles fetch_today_candles returns, except spanning several
    prior calendar days instead of resetting at today's market open - purely
    for the ADX regime gate (see market_regime.compute_intraday_adx_level's
    callers), which needs Wilder's smoothing to carry across the day
    boundary the way a real charting platform's ADX does, rather than
    starting from zero every morning. Shares _today_candles_cache with
    fetch_today_candles - the 3-element cache key (which includes
    lookback_days) never collides with that function's 2-element one."""
    cache_key = (instrument["instrument_token"], timeframe, lookback_days)
    cached = _today_candles_cache.get(cache_key)
    if cached and time.time() - cached["fetched_at"] < TODAY_CANDLES_CACHE_TTL_SECONDS:
        return cached["candles"]

    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "5minute")
    from_dt = ist_time.now_ist() - datetime.timedelta(days=lookback_days)
    candles = kite.historical_data(instrument["instrument_token"], from_dt, ist_time.now_ist(), interval)
    _today_candles_cache[cache_key] = {"candles": candles, "fetched_at": time.time()}
    return candles


def align_adx_to_candles(adx_candles: list[dict], target_candles: list[dict], period: int = 14) -> list[float | None]:
    """One ADX(period) reading per target candle, using whichever adx_candles
    entry most recently closed at or before it - the same "value in effect"
    lookup detect_signals' own bias/VWAP/SMA tracking already uses for the
    entry-timeframe candles. Lets a chart show the SAME continuous ADX the
    live entry gate is actually checking at each moment (see
    market_regime.compute_intraday_adx_level's continuous-history callers),
    not a today-only figure that reads 0 for the first ~2 hours of every
    session (see TREND_ADX_LOOKBACK_DAYS)."""
    if not adx_candles or not target_candles:
        return [None] * len(target_candles)

    adx_series = indicators.compute_adx(adx_candles, period=period)
    adx_dates = [c["date"] for c in adx_candles]
    result = []
    idx = -1
    n = len(adx_dates)
    for tc in target_candles:
        while idx + 1 < n and adx_dates[idx + 1] <= tc["date"]:
            idx += 1
        result.append(adx_series[idx] if idx >= 0 else None)
    return result


def chart_payload(bias_candles: list[dict], entry_candles: list[dict]) -> dict:
    """JSON-serializable {candles, vwap, sma, signals, bollinger, rsi, macd}
    for the live "today" chart / backtest per-day chart (shared shape, same
    convention as smc_strategy.chart_payload) - candles are the ENTRY
    timeframe's, since that's what a rejection/breakout actually happens on
    and what the frontend marks signals against; vwap/sma/bollinger/rsi/macd
    are all computed off that same entry-timeframe series so the lines drawn
    on the chart line up with the candles they're drawn over (bias_candles'
    own VWAP/SMA, on a coarser timeframe, only feed detect_signals - they
    aren't separately charted)."""
    vwap = compute_vwap_series(entry_candles) if entry_candles else []
    sma = compute_sma_series(entry_candles) if entry_candles else []
    signals = detect_signals(bias_candles, entry_candles) if bias_candles and entry_candles else []
    bollinger = indicators.compute_bollinger_bands(entry_candles) if entry_candles else {"upper": [], "middle": [], "lower": []}
    rsi = indicators.compute_rsi(entry_candles) if entry_candles else []
    macd = indicators.compute_macd(entry_candles) if entry_candles else {"macd": [], "signal": [], "histogram": []}
    return {
        "candles": [{**c, "date": str(c["date"])} for c in entry_candles],
        "vwap": vwap,
        "sma": sma,
        "signals": [{**s, "date": str(s["date"])} for s in signals],
        "bollinger": bollinger,
        "rsi": rsi,
        "macd": macd,
    }


def option_chart_payload(kite, position: dict, timeframe: str) -> dict:
    """The currently-held option's own candles for today, alongside the
    live analogue of the future chart's swing-based stop level: the lowest
    low / highest high the option's own price has actually reached so far
    today. Unlike the future's stop-loss/target (fixed underlying levels
    known in advance), the option's swing low/high can only be read off its
    own realized price action - there's no way to project a target level in
    premium terms ahead of time, since premium doesn't move linearly with
    the underlying. entry is included so the frontend can mark the actual
    buy point without a second lookup."""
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
    """The position's option's current premium, from the same live-quote
    cache the rest of the dashboard uses. Usually one of the current
    nearest-expiry chain's keys - but on/near expiry day the entry may have
    rolled forward to next week's contract (see
    options_selector.select_strike_by_delta's min_days_to_expiry), which
    only the rolled_forward_option_quotes cache has, so that's checked as a
    fallback."""
    cache = market_data.get_cache()
    key = f"NFO:{position['option_tradingsymbol']}"
    quote = cache["option_quotes"].get(key) or cache.get("rolled_forward_option_quotes", {}).get(key)
    return quote["last_price"] if quote else None


def _fetch_option_candles_today(kite, instrument_token: int, timeframe: str) -> list[dict]:
    """Today's candles so far (market open to now) for a given option
    instrument - used both for the EMA trailing-stop check on an open
    position, and (at entry time) to find that option's own swing low so
    far for the initial stop."""
    if ist_time.before_market_open_today():
        return []

    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "5minute")
    return kite.historical_data(
        instrument_token, ist_time.market_open_today_ist(), ist_time.now_ist(), interval
    )


def _paper_fill(transaction_type: str, price: float) -> dict:
    """Simulates an immediate fill at the given live price - never calls
    order_service/kite.place_order. Used only for a position stamped
    paper_mode=True at entry (see _enter_position) - VWAP's own per-strategy
    paper toggle (state_store.get_strategy_settings()["paper_mode"]),
    independent of the shared app-wide dry_run flag every OTHER real
    strategy still uses. Same shape/reasoning as future_strategy._paper_fill
    - no real order, no fill uncertainty, so unlike the real order path
    there's nothing to wait on or retry."""
    return {"order_id": f"PAPER-{uuid.uuid4().hex[:10]}", "status": "paper_fill", "transaction_type": transaction_type, "price": price}


def _submit_order(order: dict) -> tuple[dict | None, str | None]:
    """Both our own pre-flight checks (OrderValidationError) AND a real
    rejection from Kite itself (KiteException - margin shortfall, a risk
    check, a network blip on the live place_order call) must be caught here -
    letting either escape would abort the whole tick/signal-check before it
    finishes, leaving the same signal to be retried indefinitely instead of
    failing once and moving on (see the identical reasoning in
    straddle_strategy._submit_order). Returns (result, error) - error is the
    actual exception text, surfaced on entry_failed/exit events so a failure
    is self-diagnosing from the dashboard instead of a bare null order_result."""
    try:
        preview = order_service.preview(order)
        return order_service.place(preview["confirmation_token"], confirm=True), None
    except (order_service.OrderValidationError, KiteException) as e:
        logger.exception("strategy order failed: %s", order)
        return None, str(e)


def _finalize_close(position: dict, pending: dict) -> None:
    """The pending close's order is confirmed FILLED - logs the real "exit"
    event (with realized points/pnl_inr, see app.services.pnl_report) and
    actually removes the position from tracking."""
    exit_price = pending["exit_price"]
    state_store.log_strategy_signal({
        "event": "exit", "reason": pending["reason"], "position": position,
        "exit_price": exit_price,
        "points": exit_price - position["entry_price"],
        "pnl_inr": (exit_price - position["entry_price"]) * position["quantity"],
    })
    state_store.close_strategy_position(position["id"])
    risk_control.check_and_pause_on_losing_streak()


def _attempt_close(kite, position: dict, reason: str, exit_price: float) -> None:
    """Closes the option actually held - not an offsetting futures order.
    Monitoring is still based on the underlying (see _manage_open_positions),
    but what's bought/sold is the option select_strike_by_delta picked.

    Always SELL to close, regardless of direction: a LONG signal buys a
    CALL and a SHORT signal buys a PUT, but both are opened via BUY (this
    strategy only ever buys options, never writes/sells naked ones), so
    both are closed via SELL - direction no longer picks the exit side the
    way it did when this traded the future directly.

    Called both to START a close and, on every later tick while one is in
    flight, to check on / retry it. Never assumes a submitted order has
    filled just because Kite accepted it (place_order() only confirms
    acceptance, not execution of what order_service actually places as a
    banded LIMIT order for NFO) - a real incident in the sibling
    straddle_strategy showed why: assuming "placed" meant "closed" let a
    still-open position get silently dropped from tracking. Here that would
    mean this position stops being monitored (no more stop-loss/target/EOD
    checks) while it may still be open for real - so instead: wait
    STRATEGY_CLOSE_GRACE_PERIOD_SECONDS for the order to fill, and if it
    hasn't, cancel the stale order and retry, up to STRATEGY_MAX_CLOSE_ATTEMPTS
    times before giving up and flagging the position for manual
    intervention rather than either abandoning or endlessly retrying it.

    A position stamped paper_mode=True (see _enter_position) skips all of
    this real-order/fill-uncertainty machinery entirely and finalizes
    immediately - there's no real order to wait on, cancel, or retry.
    Checked on the POSITION'S OWN stored flag, not the strategy's current
    live paper-mode setting - deliberately, so flipping the setting later
    can never change how an ALREADY-OPEN position's close is handled (the
    exact bug class behind the real 2026-07-28 Iron Condor incident, where a
    position's dry-run status was read fresh at close time from a shared
    flag instead of tied to what it actually was at entry)."""
    if position.get("paper_mode"):
        _finalize_close(position, {"reason": reason, "exit_price": exit_price})
        return

    prior = position.get("pending_close")
    now = ist_time.now_ist()
    grace_elapsed = prior is not None and (
        now - datetime.datetime.fromisoformat(prior["attempted_at"])
    ).total_seconds() >= STRATEGY_CLOSE_GRACE_PERIOD_SECONDS

    if prior is not None and not grace_elapsed:
        if prior.get("order_id") and order_filled(kite, prior["order_id"]):
            _finalize_close(position, prior)
        return

    attempt_number = position.get("close_attempt_count", 0) + 1
    if prior is not None and attempt_number > STRATEGY_MAX_CLOSE_ATTEMPTS:
        state_store.log_strategy_signal({
            "event": "close_failed_manual_intervention_required", "reason": reason, "position": position,
            "detail": (
                f"Close did not fill after {STRATEGY_MAX_CLOSE_ATTEMPTS} attempts - stopped retrying "
                "automatically. Check the broker account directly and clear this position manually."
            ),
        })
        state_store.update_strategy_position(position["id"], {"needs_manual_intervention": True})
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
        "source": f"strategy:vwap:exit:{reason}",
    })
    pending_now = {
        "reason": reason, "exit_price": exit_price,
        "order_id": result.get("order_id") if result else None,
        "error": error, "attempted_at": str(now),
    }
    state_store.log_strategy_signal({
        "event": "exit_attempted", "reason": reason, "position": position, "order_result": result, "detail": error,
        "attempt_number": attempt_number,
    })
    state_store.update_strategy_position(position["id"], {
        "close_attempt_count": attempt_number,
        "pending_close": pending_now,
    })


def _is_trailing_active(position: dict, price: float) -> bool:
    """Once a position's unrealized PREMIUM profit reaches
    STRATEGY_TRAIL_TRIGGER_R times its initial risk (entry premium minus
    stop premium - see compute_premium_stop_loss/STRATEGY_MAX_STOPLOSS_PCT)
    on ANY tick, trailing engages and STAYS engaged from then on - persisted on
    the position itself (state_store.update_strategy_position), since a
    later tick's premium dipping back below 1R must not un-arm it (matches
    the backtest's own sticky trailing-stop simulation; each call here
    would otherwise be stateless, re-deriving "is profit >= 1R right now"
    fresh every tick). No direction branching - a bought option (CE or PE)
    is always long premium: profit is simply current price minus entry."""
    entry = position["entry_price"]
    initial_risk = entry - position["stop_loss"]
    if initial_risk <= 0:
        return False

    if position.get("trailing_active", False):
        return True

    unrealized = price - entry
    if unrealized >= STRATEGY_TRAIL_TRIGGER_R * initial_risk:
        state_store.update_strategy_position(position["id"], {"trailing_active": True})
        return True
    return False


def _manage_open_positions(kite, timeframe: str) -> None:
    """Stop/target/trailing-stop are evaluated against the OPTION'S OWN
    premium (see the module docstring) - not the underlying future's price.
    The option's own candles (needed for the swing-low trailing stop) are
    only fetched per position once trailing has actually engaged, since
    that's the only time they're needed - a position not yet profitable
    enough to trail costs nothing extra beyond its own current-quote lookup.

    The trailing stop level itself is persisted on the position
    (trailing_stop) and only ever ratcheted up (see
    compute_swing_low_trailing_stop) - it's seeded from the position's
    original fixed stop the first time trailing engages, then only moves
    when a new, higher confirmed swing low forms in the option's own candles
    since entry.

    Every open position is checked and closed independently - there's no
    cap of one open position at a time, so a LONG and a SHORT (or several of
    the same direction, up to the daily trade cap) can be open together, each
    monitored against its own stop-loss/target.

    Precedence when more than one exit condition is technically satisfied at
    once: the original fixed stop first (the hard safety net, regardless of
    whether trailing has engaged), then the trailing stop, then the target,
    then EOD square-off. Once trailing engages (1R profit reached), the
    fixed target stops applying at all - only the trailing stop, the hard
    stop, or EOD close the trade from there, so a trade that keeps running
    isn't capped at its original target."""
    positions = state_store.get_strategy_positions()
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
                state_store.update_strategy_position(position["id"], {"trailing_stop": trailing_stop})
            hit_trail_stop = price <= trailing_stop

        if hit_stop:
            _attempt_close(kite, position, "stop_loss", price)
        elif hit_trail_stop:
            _attempt_close(kite, position, "trail_stop", price)
        elif hit_target:
            _attempt_close(kite, position, "target", price)
        elif ist_time.is_past_ist_time(STRATEGY_EOD_SQUAREOFF_TIME):
            _attempt_close(kite, position, "eod_squareoff", price)


def compute_dynamic_lots(kite, risk_per_share: float, lot_size: float, risk_pct: float = STRATEGY_RISK_PCT) -> int | None:
    """Lots to trade so the position's real max loss if the stop is hit
    (risk_per_share x lot_size x lots) comes out to ~risk_pct of available
    margin - the standard "risk a fixed % of capital per trade" rule (1-2%
    is the common range), computed directly from the trade's OWN stop
    distance rather than derived from a flat capital-allocation percentage
    that would only approximate a risk target as a side effect of whatever
    the stop-loss % happens to be (and drift if that ever changes) - see
    trade_bot.py's own margin-based sizing, the real gap this fixes (this
    app's lot count previously had no link to account capital at all).
    Returns None if margin data couldn't be resolved (a Kite API hiccup -
    the caller should fall back to the fixed default rather than block
    trading over a data gap), or an int (which may be 0) once margin was
    actually resolved - 0 is a real "can't afford even 1 lot at this risk
    budget" answer, and the caller should skip the trade rather than force
    a lot count it can't back."""
    try:
        margins = kite.margins("equity")
        available = margins.get("available", {}).get("live_balance", 0)
    except Exception:
        logger.exception("margins fetch failed - falling back to the fixed lot default")
        return None
    if available <= 0 or risk_per_share <= 0:
        return None
    risk_budget = available * risk_pct
    return int(risk_budget / (risk_per_share * lot_size))


def _enter_position(signal: dict, kite, timeframe: str, bias: dict | None = None, paper_mode: bool = False) -> None:
    option = options_selector.select_strike_by_delta(
        kite, signal["direction"],
        premium_max=STRATEGY_PREMIUM_MAX,
    )
    if option is None:
        state_store.log_strategy_signal({
            "event": "entry_skipped",
            "reason": "no_strike_in_delta_band",
            "signal": {**signal, "date": str(signal["date"])},
            "detail": f"No strike in delta band [{STRATEGY_DELTA_MIN}, {STRATEGY_DELTA_MAX}] also priced at or below {STRATEGY_PREMIUM_MAX}",
        })
        return

    entry_premium = option["ltp"]
    # The option's own CONFIRMED swing low so far today, up to entry - the
    # option-premium analogue of the underlying's swing-based stop (see
    # compute_premium_stop_loss/compute_confirmed_swing_low). A fresh fetch
    # since this specific contract was only just selected above - there's no
    # continuous history for "the option that would eventually be picked"
    # before this moment. Falls back to the simple lowest-low-so-far if no
    # swing has actually confirmed yet (e.g. very early in the day) - some
    # anchor is better than none while there isn't enough data for a real
    # pivot to have formed. Computed BEFORE placing the order (unlike
    # before) since lot sizing itself now needs this trade's own risk
    # distance - see compute_dynamic_lots.
    option_candles_today = _fetch_option_candles_today(kite, option["instrument_token"], timeframe)
    swing_low = compute_confirmed_swing_low(option_candles_today)
    if swing_low is None:
        swing_low = min((c["low"] for c in option_candles_today), default=None)
    # Cap as a PERCENTAGE of entry premium, not a flat points value - see
    # config.STRATEGY_MAX_STOPLOSS_PCT for why (consistent risk-as-% across
    # trades regardless of which option's premium level got selected).
    max_stoploss_points = entry_premium * STRATEGY_MAX_STOPLOSS_PCT
    stop_loss_premium = compute_premium_stop_loss(entry_premium, swing_low, max_stoploss_points)
    risk = entry_premium - stop_loss_premium
    target_premium = entry_premium + STRATEGY_TARGET_RR_RATIO * risk

    dynamic_lots = compute_dynamic_lots(kite, risk, option["lot_size"])
    if dynamic_lots is None:
        lots = STRATEGY_LOTS_PER_TRADE  # margin data unavailable - fall back to the fixed default
    elif dynamic_lots < 1:
        state_store.log_strategy_signal({
            "event": "entry_skipped",
            "reason": "insufficient_margin",
            "signal": {**signal, "date": str(signal["date"])},
            "option": option,
            "detail": f"Available margin can't cover even 1 lot at {STRATEGY_RISK_PCT*100:.0f}% risk (risk/lot {risk * option['lot_size']:.2f}).",
        })
        return
    else:
        # A tight stop (small `risk`) means the same risk_pct budget divides
        # into MORE lots, not fewer - real incident 2026-07-28: two otherwise
        # good signals (unusually tight swing-based stops) computed 5 and 7
        # lots and were rejected outright by order_service's hard MAX_FUTURES_
        # LOTS_PER_TRADE safety check, losing the trade entirely. Clamping
        # here instead means a tight-stop setup still gets taken at the cap -
        # which is actually LOWER real risk than a normal capped trade at a
        # wider stop, so there's no safety reason to discard it.
        lots = min(dynamic_lots, MAX_FUTURES_LOTS_PER_TRADE)

    quantity = lots * option["lot_size"]
    if paper_mode:
        # Never calls order_service/kite.place_order - see _paper_fill and
        # the paper_mode branch in _attempt_close. Sizing above still uses
        # REAL margin data (compute_dynamic_lots) so this stays a faithful
        # simulation of what a real trade would have sized to, not just the
        # order placement being skipped.
        result, error = _paper_fill("BUY", entry_premium), None
    else:
        result, error = _submit_order({
            "tradingsymbol": option["tradingsymbol"],
            "exchange": "NFO",
            "transaction_type": "BUY",  # always BUY to open - CE for LONG, PE for SHORT
            "quantity": quantity,
            "order_type": "MARKET",
            "product": "MIS",
            "source": "strategy:vwap:entry",
        })

    log_entry = {
        "event": "entry",
        "signal": {**signal, "date": str(signal["date"])},
        "option": option,
        "order_result": result,
        "bias": bias,  # advisory only - see _check_for_entry_signal, doesn't gate the trade
    }
    if result is None:
        state_store.log_strategy_signal({**log_entry, "event": "entry_failed", "detail": error})
        return

    # Kite ACCEPTING the order (result is not None) only means it was
    # placed, never that it executed - see order_fill.wait_for_entry_fill's
    # docstring for the real 2026-07-22 incident (SMC) this guards against.
    # Never record a position for an order that didn't actually fill. Paper
    # fills have no such uncertainty (there's no real order to check) - a
    # PAPER- order id isn't a real Kite order id, so calling
    # wait_for_entry_fill on one would wrongly read as "never filled" every
    # time, which is why paper_mode skips this check entirely rather than
    # just happening to pass it.
    order_id = result.get("order_id")
    if not paper_mode and (not order_id or not wait_for_entry_fill(kite, order_id)):
        if order_id:
            cancel_order_safe(kite, order_id)
        state_store.log_strategy_signal({
            **log_entry, "event": "entry_not_filled",
            "detail": "Order was accepted but did not fill in time - cancelled, no position recorded.",
        })
        return

    log_entry["entry_premium_spike_ratio"] = compute_premium_spike_ratio(option_candles_today, entry_premium)

    state_store.add_strategy_position({
        "paper_mode": paper_mode,
        "direction": signal["direction"],
        "stop_loss": stop_loss_premium,
        "target": target_premium,
        "entry_underlying_price": signal["entry_price"],  # underlying's own close at signal time - reference/audit only now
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
    state_store.increment_trades_today()
    state_store.log_strategy_signal(log_entry)


def _check_for_entry_signal(
    kite, bias_candles: list[dict], entry_candles: list[dict],
    entry_timeframe: str, max_trades_per_day: int, paper_mode: bool = False,
) -> None:
    # Only one VWAP position open at a time - a fresh signal while one is
    # already live is skipped rather than stacking a second concurrent
    # position in this strategy (still independent of ORB/SMC/Straddle,
    # each of which has its own single-position gate).
    if state_store.get_strategy_positions():
        return

    if state_store.get_trades_today() >= max_trades_per_day:
        return

    if len(bias_candles) < 2 or len(entry_candles) < 2:
        return

    signals = detect_signals(
        bias_candles, entry_candles,
        require_slope=STRATEGY_REQUIRE_SLOPE,
        slope_lookback_candles=STRATEGY_SLOPE_LOOKBACK_CANDLES,
        slope_min_points=STRATEGY_SLOPE_MIN_POINTS,
    )
    if not signals:
        return

    latest = signals[-1]
    latest_date_str = str(latest["date"])
    if state_store.get_last_processed_signal_at() == latest_date_str:
        return  # already acted on (or already attempted) this exact signal

    state_store.set_last_processed_signal_at(latest_date_str)

    # Refuse a signal that's gone stale (e.g. sat behind the auto-pause
    # below long enough that the market has moved on since) - see
    # config.SIGNAL_MAX_STALENESS_MINUTES for the real incident.
    if is_signal_stale(latest["date"]):
        state_store.log_strategy_signal({
            "event": "entry_skipped",
            "reason": "signal_stale",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": f"Signal is older than {SIGNAL_MAX_STALENESS_MINUTES} minutes - market has likely moved on",
        })
        return

    # Auto risk control: 2+ consecutive losing trades combined across all
    # four strategies pauses NEW entries only - see app.services.risk_control
    # for why this is deliberately separate from the manual kill switch
    # (which also blocks closing an already-open position).
    if risk_control.entries_paused():
        state_store.log_strategy_signal({
            "event": "entry_skipped",
            "reason": "auto_paused_consecutive_losses",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": "New entries auto-paused after consecutive losing trades",
        })
        return

    # Combined daily loss limit - see app.services.risk_control.daily_loss_limit_hit.
    if risk_control.daily_loss_limit_hit(kite):
        state_store.log_strategy_signal({
            "event": "entry_skipped",
            "reason": "daily_loss_limit_hit",
            "signal": {**latest, "date": str(latest["date"])},
            "detail": f"Today's combined realized loss has breached {RISK_CONTROL_DAILY_LOSS_LIMIT_PCT*100:.1f}% of available margin - no new entries until tomorrow.",
        })
        return

    # The live ADX regime gate (config.TREND_STRATEGY_MIN_ADX) was removed
    # 2026-07-17 after three independent backtests (the original 8-combo
    # filter grid search, then a focused ADX-on/off A/B, then a repeat over
    # a wider 8-trading-day window including that same day) all found it
    # net-negative - ADX-off consistently won on BOTH win rate and net
    # points, not just trade count (e.g. the widest test: 37.5% win rate /
    # +17.4 net points with the gate off vs 33.3% / +4.25 with it on). The
    # gate was originally added because of a real incident (2026-07-09,
    # daily ADX ~17.5), but kept blocking good setups later (see the
    # 2026-07-17 13:49 SHORT signal, which passed every other filter and
    # only got skipped here) without the backtested edge to justify it.

    # Cross-strategy direction conflict check (has_open_position_in_direction)
    # removed 2026-08-09 - it was blocking far more real signals than the
    # 2026-07-09 incident it guarded against justified (9 skips in the week
    # of 2026-08-03 alone, vs 4 actual trades). Each strategy's own single-
    # position gate above (state_store.get_strategy_positions()) still stops
    # this exact strategy from stacking a second position - only the
    # cross-strategy check is gone.

    # Market-wide bias (PCR) is advisory only, not a gate - see
    # app.services.market_bias. Requiring PCR to agree with every signal's
    # direction was filtering out real signals far too often (2 of the
    # day's only 3 real detections were skipped this way on 2026-07-08) -
    # the reading is still recorded alongside the entry for reference, it
    # just no longer decides whether the trade happens.
    bias = market_bias.get_live_bias()
    _enter_position(latest, kite, entry_timeframe, bias, paper_mode=paper_mode)


def _tick() -> None:
    if not kite_client.is_authenticated():
        return

    kite = kite_client.get_kite()
    future = instruments.current_nifty_future(kite)
    if not future:
        return

    settings = state_store.get_strategy_settings()
    bias_candles = fetch_today_candles(kite, future, settings["bias_timeframe"])
    entry_candles = fetch_today_candles(kite, future, settings["entry_timeframe"])

    # Position monitoring runs regardless of the enabled flag - disabling new
    # entries must never leave an already-open real position unmonitored.
    _manage_open_positions(kite, settings["entry_timeframe"])

    if settings["enabled"]:
        _check_for_entry_signal(
            kite, bias_candles, entry_candles, settings["entry_timeframe"],
            settings["max_trades_per_day"], paper_mode=settings["paper_mode"],
        )


async def strategy_loop() -> None:
    while True:
        try:
            # _tick() makes blocking kite.historical_data()/kite.quote()
            # calls - off the event loop so it can't stall every other
            # request while in flight (see market_data.refresh_loop for the
            # measured impact this class of bug has).
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("vwap strategy tick failed")
        await asyncio.sleep(STRATEGY_LOOP_SECONDS)
