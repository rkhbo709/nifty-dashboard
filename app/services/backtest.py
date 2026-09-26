"""On-demand backtest of the VWAP strategy (app.services.vwap_strategy).
Signal timing is detected on the current NIFTY FUTURE's candles across the
same two timeframes the live strategy uses (bias_timeframe for the VWAP/
SMA20 confluence bias, entry_timeframe for the rejection-candle/breakout
trigger - see vwap_strategy.detect_signals), but since the live strategy
trades a delta-selected OPTION rather than the future itself, this backtest
prices trades using that option's own real historical candles - "real data,
current week only": Kite has no history for expired weekly contracts, so
only the currently-listed week's option chain has any historical data at
all. The usable window is whatever this week has actually traded so far
(likely a few days) - see trading_days_with_data in the response.

Unlike an earlier version of this backtest, the strike is NOT fixed once at
the start of the run - it's freshly re-selected for every individual signal,
from that day's own historical option chain, exactly matching what the live
strategy does (select_strike_by_delta re-runs on every new signal). This
means fetching each candidate strike's historical candles for every day that
actually has a signal (options_selector.select_strike_from_prices is reused
here, fed historical closes instead of live quotes) - meaningfully more Kite
API calls than the old fixed-strike design (Kite's historical endpoint has
no batch mode, unlike kite.quote()), but it fixes a real accuracy problem:
a single fixed strike's premium drifts away from the target over the course
of a multi-day window as the underlying moves, so trades from early in the
week could show a wildly different premium than what the strategy would
actually have picked that day.

Reuses vwap_strategy.detect_signals()/compute_vwap_series() for signal
TIMING only - the exact same pure pattern-detection logic the live strategy
runs, applied to the future's candles. Everything about the EXIT, though,
runs entirely on the selected OPTION's own candles, not the future's: this
strategy only ever buys options (a CE for LONG, a PE for SHORT), never
writes them, so a held position is always "long premium" regardless of
which direction the underlying signal was - one universal stop/target/
trailing-stop shape, in premium points, with no direction branching needed.
The stop is that option's own most recent confirmed swing low up to entry
(see vwap_strategy.compute_premium_stop_loss/compute_confirmed_swing_low),
never more than STRATEGY_MAX_STOPLOSS_PCT of entry premium below entry - the
target is
STRATEGY_TARGET_RR_RATIO times whatever that actual risk comes out to, and
once profit reaches STRATEGY_TRAIL_TRIGGER_R times that risk, the stop
instead ratchets up to the option's own most recent confirmed swing low
since entry (and the fixed target stops applying) - see
_simulate_premium_exit. This file is only the
day-by-day orchestration and daily-cap simulation (positions can be
concurrent, matching the live strategy - no longer capped at one at a time).
"""
import datetime
import logging
import time

from app.config import (
    OPTIONS_MIN_DAYS_TO_EXPIRY,
    STRATEGY_DELTA_MAX,
    STRATEGY_DELTA_MIN,
    STRATEGY_DELTA_TARGET,
    STRATEGY_EOD_SQUAREOFF_TIME,
    STRATEGY_MAX_STOPLOSS_PCT,
    STRATEGY_MAX_STOPLOSS_POINTS,
    STRATEGY_MAX_TRADES_PER_DAY,
    STRATEGY_MAX_VWAP_DISTANCE_POINTS,
    STRATEGY_PREMIUM_MAX,
    STRATEGY_SMA_PERIOD,
    STRATEGY_STOPLOSS_BUFFER_POINTS,
    STRATEGY_STRONG_TREND_ADX,
    STRATEGY_TARGET_RR_RATIO,
    STRATEGY_TRAIL_TRIGGER_R,
    STRATEGY_VOLUME_AVG_WINDOW,
    STRATEGY_VOLUME_SURGE_MULTIPLIER,
    STRATEGY_VOLUME_SURGE_WINDOW_CANDLES,
)
from app.services import instruments, market_bias, options_selector, premium_exit
from app.services.vwap_strategy import (
    KITE_INTERVAL_BY_TIMEFRAME,
    chart_payload,
    compute_confirmed_swing_low,
    compute_premium_stop_loss,
    compute_signal_funnel,
    compute_swing_low_trailing_stop,
    detect_signals,
)

logger = logging.getLogger(__name__)

RATE_LIMIT_SLEEP_SECONDS = 0.34  # keeps us under Kite's ~3 req/sec cap
MAX_BACKTEST_DAYS = 60

# Fetching a historical candle per candidate strike is the backtest's real
# bottleneck (no batch endpoint, unlike kite.quote()) - a full NIFTY chain
# can be ~100+ strikes a side, but the delta band this app ever selects from
# (0.30-0.40, or the iron condor's 0.10-0.20) only ever lands within a few
# hundred points of the underlying. Narrowing candidates to a generous
# window around the day's own traded range before fetching cuts the
# strike-fetch count (and therefore runtime) by roughly 3-5x without
# changing which strike gets picked - deep ITM/OTM strikes this excludes
# were never going to clear the delta band anyway.
STRIKE_WINDOW_POINTS = 1000


def _strikes_within_window(keys: list[str], strikes_by_key: dict, low: float, high: float) -> list[str]:
    lo, hi = low - STRIKE_WINDOW_POINTS, high + STRIKE_WINDOW_POINTS
    return [k for k in keys if lo <= strikes_by_key[k]["strike"] <= hi]


def _fetch_day_candles(kite, token: int, day: datetime.date, interval: str) -> list[dict]:
    return premium_exit.fetch_day_candles(kite, token, day, interval)


def _price_lookup(option_candles: list[dict]):
    return premium_exit.price_lookup(option_candles)


def _simulate_premium_exit(
    entry_premium: float,
    stop_loss_premium: float,
    target_premium: float,
    option_candles_after_entry: list[dict],
    trail_trigger_r: float = STRATEGY_TRAIL_TRIGGER_R,
) -> dict | None:
    """VWAP-specific call into the shared app.services.premium_exit -
    binds STRATEGY_EOD_SQUAREOFF_TIME/compute_swing_low_trailing_stop so
    every existing call site here stays unchanged; trail_trigger_r stays a
    real parameter (default STRATEGY_TRAIL_TRIGGER_R) so a backtest can
    compare candidate values against the same historical window. See
    premium_exit.simulate_premium_exit for the exit shape itself - shared
    with app.services.orb_backtest and (eventually) smc_backtest, none of
    which are VWAP-specific."""
    return premium_exit.simulate_premium_exit(
        entry_premium, stop_loss_premium, target_premium, option_candles_after_entry,
        trail_trigger_r=trail_trigger_r,
        eod_squareoff_time=STRATEGY_EOD_SQUAREOFF_TIME,
        compute_swing_low_trailing_stop=compute_swing_low_trailing_stop,
    )


def _simulate_day(
    entry_candles: list[dict],
    signals: list[dict],
    option_data_by_direction: dict,
    strikes_by_key: dict,
    expiry_str: str,
    day: datetime.date,
    target_rr: float,
    premium_max: float = STRATEGY_PREMIUM_MAX,
    delta_target: float = STRATEGY_DELTA_TARGET,
    delta_min: float = STRATEGY_DELTA_MIN,
    delta_max: float = STRATEGY_DELTA_MAX,
    trail_trigger_r: float = STRATEGY_TRAIL_TRIGGER_R,
    max_stoploss_pct: float = STRATEGY_MAX_STOPLOSS_PCT,
) -> list[dict]:
    """option_data_by_direction is {"LONG": {key: {"lookup", "candles"}},
    "SHORT": {key: {"lookup", "candles"}}} - every CE (for LONG) / PE (for
    SHORT) candidate's own price lookup AND raw candle series for this day,
    already fetched by the caller (only for whichever directions this day's
    signals actually need). For each signal, the strike is freshly chosen
    from whichever candidates are priced at that exact moment -
    options_selector.select_strike_from_prices runs the same
    delta-band-then-closest-to-target-delta logic the live strategy uses,
    just fed a historical close instead of a live quote. The stop/target
    that actually govern the trade are then computed fresh in premium terms
    off that option's own entry price (STRATEGY_MAX_STOPLOSS_PCT of it below,
    target_rr times that above) - see _simulate_premium_exit, which walks
    the option's own candles from there, not the future's."""
    if len(entry_candles) < 2 or not signals:
        return []

    entry_tf_lookup = _price_lookup(entry_candles)
    T = options_selector._years_to_expiry(expiry_str, as_of=day)

    trades = []
    trades_today = 0

    for signal in signals:
        if trades_today >= STRATEGY_MAX_TRADES_PER_DAY:
            break

        direction = signal["direction"]
        option_data = option_data_by_direction.get(direction) or {}
        if not option_data:
            continue  # no option chain data fetched/available for this direction today

        # The future's own close stands in for the index spot at this
        # moment - an approximation (the live selector uses the index quote
        # directly) made to avoid a third historical fetch per day; the
        # future/index basis is normally small next to a weekly option's
        # own price swings.
        spot = entry_tf_lookup(signal["date"])
        if spot is None:
            continue

        candidate_prices = {
            key: price
            for key, entry in option_data.items()
            if (price := entry["lookup"](signal["date"])) is not None
        }
        if not candidate_prices:
            continue

        option = options_selector.select_strike_from_prices(
            direction, candidate_prices, strikes_by_key, spot, T,
            delta_target=delta_target, delta_min=delta_min, delta_max=delta_max, premium_max=premium_max,
        )
        if option is None:
            continue  # nothing in the delta band priced at or below the premium ceiling at this exact moment

        entry_price = option["ltp"]
        option_key = f"NFO:{option['tradingsymbol']}"
        option_candles_all = option_data[option_key]["candles"]
        candles_up_to_entry = [c for c in option_candles_all if c["date"] <= signal["date"]]
        candles_after_entry = [c for c in option_candles_all if c["date"] > signal["date"]]
        if not candles_after_entry:
            continue  # signal on the option's last candle - nothing left to exit against

        # Stop = this option's own most recent CONFIRMED swing low up to
        # entry (falling back to the simple lowest-low-so-far if none has
        # confirmed yet), capped at STRATEGY_MAX_STOPLOSS_PCT of entry
        # premium - a percentage, not a flat points value, matching the live
        # strategy exactly (see vwap_strategy._enter_position). Target scales
        # with whatever that actual risk comes out to.
        swing_low = compute_confirmed_swing_low(candles_up_to_entry)
        if swing_low is None:
            swing_low = min((c["low"] for c in candles_up_to_entry), default=None)
        max_stoploss_points = entry_price * max_stoploss_pct
        stop_loss_premium = compute_premium_stop_loss(entry_price, swing_low, max_stoploss_points)
        target_premium = entry_price + target_rr * (entry_price - stop_loss_premium)

        exit_info = _simulate_premium_exit(entry_price, stop_loss_premium, target_premium, candles_after_entry, trail_trigger_r=trail_trigger_r)
        if exit_info is None:
            continue

        # Always BUY-to-open (CE for LONG, PE for SHORT) and SELL-to-close,
        # per the live strategy's design - so P&L is always exit - entry,
        # regardless of the underlying signal's direction.
        points = exit_info["exit_price"] - entry_price

        trades.append({
            "date": str(signal["date"]),
            # Plain calendar date (not the full entry timestamp above) -
            # this is what the frontend needs to look up that day's chart
            # via /api/backtest/day, which takes a YYYY-MM-DD date.
            "trade_date": signal["date"].date().isoformat(),
            "direction": direction,
            "entry_price": entry_price,
            "stop_loss": stop_loss_premium,
            "target": target_premium,
            "exit_price": exit_info["exit_price"],
            "exit_time": str(exit_info["exit_time"]),
            "exit_reason": exit_info["exit_reason"],
            "points": points,
            "criteria": signal["criteria"],
            "pcr_bias": signal.get("pcr_bias"),
            # Which specific contract this trade used - can differ trade to
            # trade now that the strike is re-selected per signal rather
            # than fixed once for the whole run.
            "option_tradingsymbol": option["tradingsymbol"],
            "option_instrument_token": option["instrument_token"],
            "option_delta": option["delta"],
        })
        trades_today += 1

    return trades


def get_day_chart_data(
    kite, date_str: str, bias_timeframe: str, entry_timeframe: str, option_instrument_token: int | None = None,
) -> dict:
    """Candles + VWAP/SMA series + any signals for a single day, for the
    backtest chart - re-fetched on demand when a trade row is clicked rather
    than carried in the main /api/backtest response. This is the FUTURE's
    chart (matching the live strategy's own chart) - it visualizes signal
    timing, not the option pricing used for P&L.

    If option_instrument_token is given (the specific contract that trade
    row actually used, per its own option_instrument_token field - each
    trade can use a different one now), the response also includes an
    "option" key: that option's own candles for the same day/entry_timeframe,
    plus its swing_low/swing_high (the lowest low / highest high its own
    price actually reached that day) - the option-premium analogue of the
    future chart's swing-based stop level, which can't be projected in
    premium terms ahead of time since premium doesn't move linearly with the
    underlying."""
    day = datetime.date.fromisoformat(date_str)
    future = instruments.current_nifty_future(kite)
    if not future:
        raise RuntimeError("could not resolve the current NIFTY future contract")

    bias_interval = KITE_INTERVAL_BY_TIMEFRAME.get(bias_timeframe, "5minute")
    entry_interval = KITE_INTERVAL_BY_TIMEFRAME.get(entry_timeframe, "minute")
    bias_candles = _fetch_day_candles(kite, future["instrument_token"], day, bias_interval)
    entry_candles = _fetch_day_candles(kite, future["instrument_token"], day, entry_interval)
    payload = chart_payload(bias_candles, entry_candles)

    if option_instrument_token:
        option_candles = _fetch_day_candles(kite, option_instrument_token, day, entry_interval)
        payload["option"] = {
            "candles": [{**c, "date": str(c["date"])} for c in option_candles],
            "swing_low": min((c["low"] for c in option_candles), default=None),
            "swing_high": max((c["high"] for c in option_candles), default=None),
        }
    else:
        payload["option"] = None

    return payload


def run_backtest(
    kite,
    bias_timeframe: str,
    entry_timeframe: str,
    days: int,
    volume_surge_multiplier: float = STRATEGY_VOLUME_SURGE_MULTIPLIER,
    stoploss_buffer: float = STRATEGY_STOPLOSS_BUFFER_POINTS,
    target_rr: float = STRATEGY_TARGET_RR_RATIO,
    volume_surge_window_candles: int = STRATEGY_VOLUME_SURGE_WINDOW_CANDLES,
    strong_trend_adx: float = STRATEGY_STRONG_TREND_ADX,
    max_vwap_distance_points: float = STRATEGY_MAX_VWAP_DISTANCE_POINTS,
    volume_avg_window: int = STRATEGY_VOLUME_AVG_WINDOW,
    premium_max: float = STRATEGY_PREMIUM_MAX,
    delta_target: float = STRATEGY_DELTA_TARGET,
    delta_min: float = STRATEGY_DELTA_MIN,
    delta_max: float = STRATEGY_DELTA_MAX,
    trail_trigger_r: float = STRATEGY_TRAIL_TRIGGER_R,
    confirm_breakout_candles: int = 1,
    require_slope: bool = False,
    slope_lookback_candles: int = 3,
    slope_min_points: float = 1.0,
    max_stoploss_pct: float = STRATEGY_MAX_STOPLOSS_PCT,
    sma_period: int = STRATEGY_SMA_PERIOD,
) -> dict:
    days = min(days, MAX_BACKTEST_DAYS)
    future = instruments.current_nifty_future(kite)
    if not future:
        raise RuntimeError("could not resolve the current NIFTY future contract")

    option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=OPTIONS_MIN_DAYS_TO_EXPIRY)
    if not option_meta["expiry"]:
        raise RuntimeError("could not resolve the current option chain")

    bias_interval = KITE_INTERVAL_BY_TIMEFRAME.get(bias_timeframe, "5minute")
    entry_interval = KITE_INTERVAL_BY_TIMEFRAME.get(entry_timeframe, "minute")
    all_trades = []
    trading_days_with_data = 0

    today = datetime.date.today()
    for offset in range(days, 0, -1):
        day = today - datetime.timedelta(days=offset)
        if day.weekday() >= 5:  # skip weekends; holidays just come back with <2 candles
            continue

        bias_candles = _fetch_day_candles(kite, future["instrument_token"], day, bias_interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        entry_candles = _fetch_day_candles(kite, future["instrument_token"], day, entry_interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        if len(bias_candles) < 2 or len(entry_candles) < 2:
            continue
        trading_days_with_data += 1

        signals = detect_signals(
            bias_candles, entry_candles,
            stoploss_buffer=stoploss_buffer,
            target_rr=target_rr,
            volume_surge_multiplier=volume_surge_multiplier,
            volume_surge_window_candles=volume_surge_window_candles,
            strong_trend_adx=strong_trend_adx,
            max_vwap_distance_points=max_vwap_distance_points,
            volume_avg_window=volume_avg_window,
            confirm_breakout_candles=confirm_breakout_candles,
            require_slope=require_slope,
            slope_lookback_candles=slope_lookback_candles,
            slope_min_points=slope_min_points,
            sma_period=sma_period,
        )
        if not signals:
            continue

        # PCR is advisory only, not a gate - see vwap_strategy's own
        # _check_for_entry_signal for the live-strategy reasoning this
        # mirrors. Recorded alongside each trade for reference (see
        # pcr_bias below), reconstructed minute-by-minute for this whole day
        # (only paid on days that have a signal at all, matching the
        # option-chain fetch below) - it just no longer filters anything out.
        bias_series = market_bias.compute_historical_bias_series(kite, day)
        for s in signals:
            s["pcr_bias"] = market_bias.bias_at(bias_series, s["date"])

        # Only fetch a direction's candidate strikes if this day actually
        # has a signal needing it, and only within a window around the
        # day's own traded range (see STRIKE_WINDOW_POINTS) - Kite's
        # historical endpoint has no batch mode, so this is one request per
        # candidate strike, rate-limited.
        day_low = min(c["low"] for c in entry_candles)
        day_high = max(c["high"] for c in entry_candles)
        needed_directions = {s["direction"] for s in signals}
        option_data_by_direction = {}
        for direction in needed_directions:
            option_type = "CE" if direction == "LONG" else "PE"
            candidate_keys = _strikes_within_window(
                option_meta["by_type"].get(option_type, []), option_meta["strikes_by_key"], day_low, day_high
            )
            entries = {}
            for key in candidate_keys:
                token = option_meta["strikes_by_key"][key]["instrument_token"]
                candles = _fetch_day_candles(kite, token, day, entry_interval)
                time.sleep(RATE_LIMIT_SLEEP_SECONDS)
                if candles:
                    entries[key] = {"lookup": _price_lookup(candles), "candles": candles}
            option_data_by_direction[direction] = entries

        all_trades.extend(
            _simulate_day(
                entry_candles, signals, option_data_by_direction,
                option_meta["strikes_by_key"], option_meta["expiry"], day, target_rr,
                premium_max=premium_max, delta_target=delta_target,
                delta_min=delta_min, delta_max=delta_max,
                trail_trigger_r=trail_trigger_r, max_stoploss_pct=max_stoploss_pct,
            )
        )

    wins = [t for t in all_trades if t["points"] > 0]
    losses = [t for t in all_trades if t["points"] <= 0]

    equity_curve = []
    running = 0.0
    for t in all_trades:
        running += t["points"]
        equity_curve.append(running)

    return {
        "bias_timeframe": bias_timeframe,
        "entry_timeframe": entry_timeframe,
        "days": days,
        "trading_days_with_data": trading_days_with_data,
        "volume_surge_multiplier": volume_surge_multiplier,
        "stoploss_buffer": stoploss_buffer,
        "target_rr": target_rr,
        "premium_max": premium_max,
        "delta_target": delta_target,
        "expiry": option_meta["expiry"],
        "expiry_type": option_meta["expiry_type"],
        "total_trades": len(all_trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": (len(wins) / len(all_trades) * 100) if all_trades else None,
        "total_points": sum(t["points"] for t in all_trades),
        "avg_win": (sum(t["points"] for t in wins) / len(wins)) if wins else None,
        "avg_loss": (sum(t["points"] for t in losses) / len(losses)) if losses else None,
        "trades": all_trades,
        "equity_curve": equity_curve,
    }


def run_signal_funnel_report(
    kite, bias_timeframe: str, entry_timeframe: str, days: int,
    require_slope: bool = False, slope_lookback_candles: int = 3, slope_min_points: float = 1.0,
) -> dict:
    """Per-day breakdown of compute_signal_funnel's stage counts (touches ->
    rejects -> volume_fails -> pending_formed -> dropped_bias_flip/
    dropped_distance -> confirmed) - the daily version of "why didn't
    anything fire", so a day like 2026-07-21 (a real 145-point range, zero
    live signals) shows WHERE that funnel actually died (16 of 19 real
    rejection candles failed the volume filter that day) instead of just
    reporting a bare 0. No option-chain fetching at all (unlike run_backtest)
    - only the underlying future's own two candle series per day, so this is
    far cheaper and safe to run over a wider window."""
    days = min(days, MAX_BACKTEST_DAYS)
    future = instruments.current_nifty_future(kite)
    if not future:
        raise RuntimeError("could not resolve the current NIFTY future contract")

    bias_interval = KITE_INTERVAL_BY_TIMEFRAME.get(bias_timeframe, "5minute")
    entry_interval = KITE_INTERVAL_BY_TIMEFRAME.get(entry_timeframe, "minute")
    days_out = []

    today = datetime.date.today()
    for offset in range(days, 0, -1):
        day = today - datetime.timedelta(days=offset)
        if day.weekday() >= 5:
            continue

        bias_candles = _fetch_day_candles(kite, future["instrument_token"], day, bias_interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        entry_candles = _fetch_day_candles(kite, future["instrument_token"], day, entry_interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        if len(bias_candles) < 2 or len(entry_candles) < 2:
            continue

        counts = compute_signal_funnel(
            bias_candles, entry_candles,
            require_slope=require_slope, slope_lookback_candles=slope_lookback_candles, slope_min_points=slope_min_points,
        )
        days_out.append({
            "date": day.isoformat(),
            "day_range_points": max(c["high"] for c in entry_candles) - min(c["low"] for c in entry_candles),
            **counts,
        })

    return {"bias_timeframe": bias_timeframe, "entry_timeframe": entry_timeframe, "days": days_out}


def run_future_backtest(
    kite,
    bias_timeframe: str,
    entry_timeframe: str,
    days: int,
    volume_surge_multiplier: float = STRATEGY_VOLUME_SURGE_MULTIPLIER,
    stoploss_buffer: float = STRATEGY_STOPLOSS_BUFFER_POINTS,
    target_rr: float = STRATEGY_TARGET_RR_RATIO,
    volume_surge_window_candles: int = STRATEGY_VOLUME_SURGE_WINDOW_CANDLES,
    strong_trend_adx: float = STRATEGY_STRONG_TREND_ADX,
    max_vwap_distance_points: float = STRATEGY_MAX_VWAP_DISTANCE_POINTS,
    volume_avg_window: int = STRATEGY_VOLUME_AVG_WINDOW,
    trail_trigger_r: float = STRATEGY_TRAIL_TRIGGER_R,
    max_stoploss_points: float = STRATEGY_MAX_STOPLOSS_POINTS,
) -> dict:
    """Same real signal detection as run_backtest (detect_signals, on the
    future's own candles), but prices each trade by simply buying/selling
    the NIFTY FUTURE itself at the signal's own entry_price/stop_loss/target
    - all already on the future's own price scale, no option selection
    needed - walked forward via premium_exit.simulate_future_exit. No
    option-chain fetching at all (unlike run_backtest), so - like
    run_signal_funnel_report - this is cheap enough to run over a wide real
    window, and has none of a bought option's IV/theta drag. Built to
    directly answer "would trading the future instead of an option capture
    more of the real move this strategy's signals actually call?" - not
    something this app trades for real (every live strategy only ever buys
    options), purely a comparison tool."""
    days = min(days, MAX_BACKTEST_DAYS)
    future = instruments.current_nifty_future(kite)
    if not future:
        raise RuntimeError("could not resolve the current NIFTY future contract")

    bias_interval = KITE_INTERVAL_BY_TIMEFRAME.get(bias_timeframe, "5minute")
    entry_interval = KITE_INTERVAL_BY_TIMEFRAME.get(entry_timeframe, "minute")
    all_trades = []
    trading_days_with_data = 0

    today = datetime.date.today()
    for offset in range(days, 0, -1):
        day = today - datetime.timedelta(days=offset)
        if day.weekday() >= 5:
            continue

        bias_candles = _fetch_day_candles(kite, future["instrument_token"], day, bias_interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        entry_candles = _fetch_day_candles(kite, future["instrument_token"], day, entry_interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        if len(bias_candles) < 2 or len(entry_candles) < 2:
            continue
        trading_days_with_data += 1

        signals = detect_signals(
            bias_candles, entry_candles,
            stoploss_buffer=stoploss_buffer,
            target_rr=target_rr,
            volume_surge_multiplier=volume_surge_multiplier,
            volume_surge_window_candles=volume_surge_window_candles,
            strong_trend_adx=strong_trend_adx,
            max_vwap_distance_points=max_vwap_distance_points,
            volume_avg_window=volume_avg_window,
            max_stoploss_points=max_stoploss_points,
        )
        if not signals:
            continue

        trades_today = 0
        for signal in signals:
            if trades_today >= STRATEGY_MAX_TRADES_PER_DAY:
                break
            candles_after_entry = [c for c in entry_candles if c["date"] > signal["date"]]
            if not candles_after_entry:
                continue

            exit_info = premium_exit.simulate_future_exit(
                signal["direction"], signal["entry_price"], signal["stop_loss"], signal["target"],
                candles_after_entry, trail_trigger_r, STRATEGY_EOD_SQUAREOFF_TIME, compute_swing_low_trailing_stop,
            )
            if exit_info is None:
                continue

            points = (
                exit_info["exit_price"] - signal["entry_price"] if signal["direction"] == "LONG"
                else signal["entry_price"] - exit_info["exit_price"]
            )
            all_trades.append({
                "date": str(signal["date"]),
                "trade_date": signal["date"].date().isoformat(),
                "direction": signal["direction"],
                "entry_price": signal["entry_price"],
                "stop_loss": signal["stop_loss"],
                "target": signal["target"],
                "exit_price": exit_info["exit_price"],
                "exit_time": str(exit_info["exit_time"]),
                "exit_reason": exit_info["exit_reason"],
                "points": points,
            })
            trades_today += 1

    wins = [t for t in all_trades if t["points"] > 0]
    losses = [t for t in all_trades if t["points"] <= 0]

    return {
        "bias_timeframe": bias_timeframe,
        "entry_timeframe": entry_timeframe,
        "days": days,
        "trading_days_with_data": trading_days_with_data,
        "total_trades": len(all_trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": (len(wins) / len(all_trades) * 100) if all_trades else None,
        "total_points": sum(t["points"] for t in all_trades),
        "avg_win": (sum(t["points"] for t in wins) / len(wins)) if wins else None,
        "avg_loss": (sum(t["points"] for t in losses) / len(losses)) if losses else None,
        "trades": all_trades,
    }
