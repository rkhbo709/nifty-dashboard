"""Smart Money Concepts (ICT-style) pattern detection - pure functions, no
Kite/I-O, operating on plain candle lists (each {"date","open","high","low",
"close","volume"}). These are standard, widely-documented ICT definitions,
not bespoke inventions - see each function's docstring for the exact rule
used. Building blocks, in the order a setup actually forms:

1. compute_swing_points - the raw swing-high/swing-low sequence a chart is
   built from (same "both neighbors" definition already used for
   vwap_strategy.compute_swing_low_trailing_stop).
2. compute_liquidity_pools - where stops obviously cluster: the prior day's
   high/low, or two-or-more swing highs/lows sitting within a tight
   tolerance of each other ("equal highs/lows").
3. detect_liquidity_sweep - price wicks through a pool then closes back on
   the other side within a short lookback - a "sweep and reject."
4. detect_choch - the first break of market structure in the OPPOSITE
   direction of whatever swing preceded the sweep - the reversal signal this
   strategy actually keys off.
5. find_order_block / find_fair_value_gaps - the "zone" (last opposite candle
   before the impulsive move, or the 3-candle imbalance it left behind) a
   retest entry is keyed to.
6. compute_premium_discount_zone - the current dealing range's 50% midpoint;
   entries are only valid on the "cheap" half of the range for their
   direction (discount for LONG, premium for SHORT).

detect_smc_signals ties these into one pipeline, on two separate candle
series (a BIAS timeframe for structure, an ENTRY timeframe for the actual
retest/confirmation) - see app.services.smc_strategy for the live/backtest
orchestration around it.
"""
import datetime


def compute_swing_points(candles: list[dict]) -> list[dict]:
    """A candle is a confirmed swing high (low) if its high (low) sits above
    (below) BOTH immediate neighbors' highs (lows) - only candles with both
    neighbors available (index 1..len-2) can ever be confirmed. Returns a
    list of {"index", "type": "high"|"low", "price", "date"}, in candle
    order - a single candle can appear as both a swing high and a swing low
    in degenerate/noisy data, so both are emitted independently."""
    points = []
    for i in range(1, len(candles) - 1):
        prev_c, c, next_c = candles[i - 1], candles[i], candles[i + 1]
        if c["high"] > prev_c["high"] and c["high"] > next_c["high"]:
            points.append({"index": i, "type": "high", "price": c["high"], "date": c["date"]})
        if c["low"] < prev_c["low"] and c["low"] < next_c["low"]:
            points.append({"index": i, "type": "low", "price": c["low"], "date": c["date"]})
    return points


def _cluster_equal_levels(swing_points: list[dict], point_type: str, tolerance_pct: float) -> list[dict]:
    """Groups swing points of one type (all "high" or all "low") into
    clusters of 2+ within tolerance_pct of each other (sorted by price,
    greedily chained - each point compared to the previous one in sorted
    order, not the cluster's first, so a slow drift across many points
    doesn't get treated as one giant "equal level"). Returns one pool per
    cluster, at that cluster's average price."""
    points = sorted((p for p in swing_points if p["type"] == point_type), key=lambda p: p["price"])
    if len(points) < 2:
        return []

    pools = []
    cluster = [points[0]]
    for p in points[1:]:
        prev_price = cluster[-1]["price"]
        if prev_price and abs(p["price"] - prev_price) / prev_price * 100 <= tolerance_pct:
            cluster.append(p)
        else:
            if len(cluster) >= 2:
                pools.append(cluster)
            cluster = [p]
    if len(cluster) >= 2:
        pools.append(cluster)

    return [
        {
            "price": sum(p["price"] for p in c) / len(c),
            "pool_type": point_type,
            "source": "equal_highs" if point_type == "high" else "equal_lows",
        }
        for c in pools
    ]


def compute_liquidity_pools(
    swing_points: list[dict],
    prior_day_high: float | None = None,
    prior_day_low: float | None = None,
    tolerance_pct: float = 0.05,
) -> list[dict]:
    """Returns every liquidity pool - {"price", "pool_type": "high"|"low",
    "source"} - a "high" pool sits above price (sweeping it sets up a SHORT:
    price wicks above then rejects down); a "low" pool sits below (sweeping
    it sets up a LONG). Sources: the prior trading day's high/low (if given -
    missing on the very first day of data, or a fetch failure, degrades
    gracefully to equal-highs/lows only) and clusters of 2+ swing highs/lows
    within tolerance_pct of each other."""
    pools = []
    if prior_day_high is not None:
        pools.append({"price": prior_day_high, "pool_type": "high", "source": "pdh"})
    if prior_day_low is not None:
        pools.append({"price": prior_day_low, "pool_type": "low", "source": "pdl"})

    pools.extend(_cluster_equal_levels(swing_points, "high", tolerance_pct))
    pools.extend(_cluster_equal_levels(swing_points, "low", tolerance_pct))
    return pools


def detect_liquidity_sweep(candles: list[dict], pool: dict, lookback_candles: int) -> dict | None:
    """Scans forward for the FIRST candle that wicks through the pool level,
    then (that same candle, or one within the next lookback_candles - a
    prompt "sweep and reject", not an eventual drift back) closes back on
    the other side. A "low" pool sweep sets up LONG (wicks below, closes
    back above); a "high" pool sweep sets up SHORT (wicks above, closes back
    below). Returns {"sweep_index", "reject_index", "direction"} for the
    first such sweep found, or None."""
    direction = "LONG" if pool["pool_type"] == "low" else "SHORT"

    for i, candle in enumerate(candles):
        wicked_through = candle["low"] < pool["price"] if direction == "LONG" else candle["high"] > pool["price"]
        if not wicked_through:
            continue

        window = candles[i:i + lookback_candles]
        for j_offset, reject_candle in enumerate(window):
            rejected = (
                reject_candle["close"] > pool["price"] if direction == "LONG"
                else reject_candle["close"] < pool["price"]
            )
            if rejected:
                return {"sweep_index": i, "reject_index": i + j_offset, "direction": direction}
        # This particular wick didn't reject within the lookback - keep
        # scanning forward for a later, cleaner sweep of the same level.

    return None


def detect_choch(candles: list[dict], swing_points: list[dict], after_index: int, direction: str) -> dict | None:
    """Change of Character: after a sweep (direction already tells us which
    way it implies a reversal), find the most recent swing point that would
    need to break for that reversal - the last swing HIGH at/before
    after_index for a LONG reversal (the prevailing "lower high" in what was
    a downtrend), or the last swing LOW for a SHORT reversal - then scan
    candles AFTER after_index for the first one whose CLOSE actually breaks
    it. Returns {"choch_index", "direction", "broken_level"}, or None if
    there's no such swing point to break, or price never breaks it."""
    swing_type = "high" if direction == "LONG" else "low"
    candidates = [p for p in swing_points if p["type"] == swing_type and p["index"] <= after_index]
    if not candidates:
        return None
    broken_level = candidates[-1]["price"]

    for i in range(after_index + 1, len(candles)):
        close = candles[i]["close"]
        broke = close > broken_level if direction == "LONG" else close < broken_level
        if broke:
            return {"choch_index": i, "direction": direction, "broken_level": broken_level}

    return None


def find_order_block(candles: list[dict], from_index: int, choch_index: int, direction: str) -> dict | None:
    """The last opposite-colored candle before the impulsive move that
    caused the CHoCH - for a LONG (bullish) setup, the last RED candle
    before the up-move; for SHORT, the last GREEN candle before the
    down-move. Scans backward from just before choch_index down to
    from_index (the sweep's reject point). Returns {"index","high","low"},
    or None if no opposite-colored candle exists in that range."""
    for i in range(choch_index - 1, from_index - 1, -1):
        candle = candles[i]
        is_red = candle["close"] < candle["open"]
        is_green = candle["close"] > candle["open"]
        if direction == "LONG" and is_red:
            return {"index": i, "high": candle["high"], "low": candle["low"]}
        if direction == "SHORT" and is_green:
            return {"index": i, "high": candle["high"], "low": candle["low"]}
    return None


def find_fair_value_gaps(candles: list[dict], from_index: int, to_index: int, direction: str) -> list[dict]:
    """3-candle imbalance within [from_index, to_index]: bullish (LONG) - the
    3rd candle's low sits above the 1st candle's high, leaving a gap neither
    the middle candle nor anything since has filled; bearish (SHORT) mirrors
    (3rd candle's high below the 1st's low). Returns every such gap found,
    in candle order, as {"index" (the middle candle), "gap_low","gap_high"}."""
    gaps = []
    for i in range(from_index, to_index - 1):
        if i + 2 > to_index:
            break
        first, third = candles[i], candles[i + 2]
        if direction == "LONG" and third["low"] > first["high"]:
            gaps.append({"index": i + 1, "gap_low": first["high"], "gap_high": third["low"]})
        elif direction == "SHORT" and third["high"] < first["low"]:
            gaps.append({"index": i + 1, "gap_low": third["high"], "gap_high": first["low"]})
    return gaps


def compute_premium_discount_zone(swing_points: list[dict], as_of_index: int) -> dict | None:
    """The current "dealing range" - the most recent swing low and most
    recent swing high at/before as_of_index - split at its midpoint
    (equilibrium). Returns {"low","high","equilibrium"}, or None if either
    side hasn't formed yet (not enough history)."""
    highs = [p for p in swing_points if p["type"] == "high" and p["index"] <= as_of_index]
    lows = [p for p in swing_points if p["type"] == "low" and p["index"] <= as_of_index]
    if not highs or not lows:
        return None

    low, high = lows[-1]["price"], highs[-1]["price"]
    if low > high:
        low, high = high, low
    return {"low": low, "high": high, "equilibrium": (low + high) / 2}


def _in_entry_window(candle_date: datetime.datetime, start: str, end: str) -> bool:
    hh_mm = candle_date.strftime("%H:%M")
    return start <= hh_mm <= end


def _find_retest_confirmation(
    entry_candles: list[dict], zone: dict, direction: str, after_time,
    window_candles: int, entry_window_start: str, entry_window_end: str,
) -> dict | None:
    """Watches entry-TF candles after the bias-TF CHoCH for price returning
    into the order-block/FVG zone (a "retest") and then a confirmation
    candle closing back out of it in the setup's own direction (the same
    "whole-candle confirmation" convention as VWAP/ORB) - the same candle
    can both enter and confirm. Gives up after window_candles candles."""
    candidates = [c for c in entry_candles if c["date"] > after_time][:window_candles]

    entered_zone = False
    for candle in candidates:
        touches_zone = candle["low"] <= zone["high"] and candle["high"] >= zone["low"]
        if touches_zone:
            entered_zone = True

        if not entered_zone or not _in_entry_window(candle["date"], entry_window_start, entry_window_end):
            continue

        if direction == "LONG" and candle["close"] > zone["high"] and candle["close"] > candle["open"]:
            return {"date": candle["date"], "entry_price": candle["close"]}
        if direction == "SHORT" and candle["close"] < zone["low"] and candle["close"] < candle["open"]:
            return {"date": candle["date"], "entry_price": candle["close"]}

    return None


def detect_smc_signals(
    bias_candles: list[dict],
    entry_candles: list[dict],
    prior_day_high: float | None = None,
    prior_day_low: float | None = None,
    equal_level_tolerance_pct: float = 0.05,
    sweep_lookback_candles: int = 3,
    retest_window_candles: int = 12,
    entry_window_start: str = "09:30",
    entry_window_end: str = "15:15",
    target_rr: float = 1.5,
) -> list[dict]:
    """The full pipeline: liquidity pool -> sweep -> CHoCH -> order block/FVG
    in the correct half of the dealing range -> entry-TF retest +
    confirmation. Returns signals in the same {"date","direction",
    "entry_price","stop_loss","target","criteria"} shape as
    vwap_strategy.detect_signals/orb_strategy.detect_orb_signals, so it
    plugs into the same chart/backtest machinery - stop_loss/target here are
    underlying-based (the zone's far edge to entry_price), for chart display
    only; the actual position exit runs on the option's own premium (see
    smc_strategy.compute_structure_stop_loss)."""
    swing_points = compute_swing_points(bias_candles)
    pools = compute_liquidity_pools(swing_points, prior_day_high, prior_day_low, equal_level_tolerance_pct)

    signals = []
    for pool in pools:
        sweep = detect_liquidity_sweep(bias_candles, pool, sweep_lookback_candles)
        if sweep is None:
            continue

        choch = detect_choch(bias_candles, swing_points, sweep["reject_index"], sweep["direction"])
        if choch is None:
            continue

        ob = find_order_block(bias_candles, sweep["reject_index"], choch["choch_index"], choch["direction"])
        fvgs = find_fair_value_gaps(bias_candles, sweep["reject_index"], choch["choch_index"], choch["direction"])
        entry_zone = ob or (fvgs[-1] if fvgs else None)
        if entry_zone is None:
            continue

        zone_dict = {"low": entry_zone["low" if "low" in entry_zone else "gap_low"],
                     "high": entry_zone["high" if "high" in entry_zone else "gap_high"]}

        dealing_range = compute_premium_discount_zone(swing_points, choch["choch_index"])
        if dealing_range is None:
            continue
        zone_mid = (zone_dict["high"] + zone_dict["low"]) / 2
        if choch["direction"] == "LONG" and zone_mid >= dealing_range["equilibrium"]:
            continue  # must be in the discount half
        if choch["direction"] == "SHORT" and zone_mid <= dealing_range["equilibrium"]:
            continue  # must be in the premium half

        choch_time = bias_candles[choch["choch_index"]]["date"]
        confirmation = _find_retest_confirmation(
            entry_candles, zone_dict, choch["direction"], choch_time,
            retest_window_candles, entry_window_start, entry_window_end,
        )
        if confirmation is None:
            continue

        entry_price = confirmation["entry_price"]
        structure_level = zone_dict["low"] if choch["direction"] == "LONG" else zone_dict["high"]
        risk = abs(entry_price - structure_level)
        stop_loss = structure_level
        target = entry_price + target_rr * risk if choch["direction"] == "LONG" else entry_price - target_rr * risk

        signals.append({
            "date": confirmation["date"],
            "direction": choch["direction"],
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "target": target,
            "structure_level": structure_level,
            "criteria": {
                "liquidity_sweep": True, "choch": True,
                "order_block_or_fvg": ob is not None or bool(fvgs),
                "premium_discount": True, "retest_confirmed": True,
            },
        })

    signals.sort(key=lambda s: s["date"])
    return signals
