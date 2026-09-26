"""On-demand backtest of the SMC strategy (app.services.smc_strategy) -
structurally identical to app.services.backtest/orb_backtest (the strike is
freshly re-selected per signal from that day's own historical option chain,
the exit walk is app.services.premium_exit's shared shape), except:

- signal timing runs on the NIFTY INDEX (not the future - see
  smc_strategy's module docstring for why), needing TWO candle series per
  simulated day: the BIAS timeframe for structure - fetched over
  SMC_BIAS_LOOKBACK_DAYS of history ending at that day's close, matching the
  live strategy's fetch_bias_candles, not just that single day - and the
  ENTRY timeframe for the retest/confirmation, still that day alone. The
  previous trading day's PDH/PDL liquidity pool is sliced out of the
  already-fetched bias range rather than fetched separately.
- the initial stop is derived from the signal's own structure_level (the
  order block/FVG's far edge), converted to premium terms via the selected
  option's own delta - see smc_strategy.compute_structure_stop_loss - not a
  swing-low/flat cap like VWAP/ORB.
"""
import datetime
import logging
import time

from app.config import (
    OPTIONS_MIN_DAYS_TO_EXPIRY,
    SMC_BIAS_LOOKBACK_DAYS,
    SMC_EOD_SQUAREOFF_TIME,
    SMC_EQUAL_LEVEL_TOLERANCE_PCT,
    SMC_MAX_STOPLOSS_POINTS,
    SMC_MAX_TRADES_PER_DAY,
    SMC_RETEST_WINDOW_CANDLES,
    SMC_SWEEP_LOOKBACK_CANDLES,
    SMC_TARGET_RR_RATIO,
    SMC_TRAIL_TRIGGER_R,
)
from app.services import instruments, market_bias, options_selector, premium_exit, smc_detection
from app.services.smc_strategy import KITE_INTERVAL_BY_TIMEFRAME, _nifty_index_instrument, _previous_trading_day, chart_payload, compute_structure_stop_loss
from app.services.vwap_strategy import compute_swing_low_trailing_stop

logger = logging.getLogger(__name__)

RATE_LIMIT_SLEEP_SECONDS = 0.34
MAX_BACKTEST_DAYS = 60
STRIKE_WINDOW_POINTS = 1000


def _strikes_within_window(keys: list[str], strikes_by_key: dict, low: float, high: float) -> list[str]:
    lo, hi = low - STRIKE_WINDOW_POINTS, high + STRIKE_WINDOW_POINTS
    return [k for k in keys if lo <= strikes_by_key[k]["strike"] <= hi]


def _fetch_day_candles(kite, token: int, day: datetime.date, interval: str) -> list[dict]:
    return premium_exit.fetch_day_candles(kite, token, day, interval)


def _fetch_range_candles(
    kite, token: int, from_day: datetime.date, to_day: datetime.date, interval: str,
) -> list[dict]:
    """Bias-timeframe history for one simulated day's structure detection -
    same idea as smc_strategy.fetch_bias_candles, but for a specific
    historical day rather than "now". Spans from_day's market open through
    to_day's market close in one call - one Kite request per simulated day,
    same call count as the old single-day fetch, just a wider window."""
    from_dt = datetime.datetime.combine(from_day, datetime.time(9, 15))
    to_dt = datetime.datetime.combine(to_day, datetime.time(15, 30))
    try:
        return kite.historical_data(token, from_dt, to_dt, interval)
    except Exception:
        logger.exception("historical_data range fetch failed for %s to %s", from_day, to_day)
        return []


def _prior_day_high_low_from_range(bias_candles: list[dict], prev_day: datetime.date) -> tuple[float | None, float | None]:
    """PDH/PDL sliced out of the already-fetched multi-day bias range,
    rather than a separate fetch - the range already covers prev_day since
    it spans SMC_BIAS_LOOKBACK_DAYS back from the simulated day."""
    prev_day_candles = [c for c in bias_candles if c["date"].date() == prev_day]
    high = max((c["high"] for c in prev_day_candles), default=None)
    low = min((c["low"] for c in prev_day_candles), default=None)
    return high, low


def _simulate_premium_exit(entry_premium, stop_loss_premium, target_premium, candles_after_entry):
    return premium_exit.simulate_premium_exit(
        entry_premium, stop_loss_premium, target_premium, candles_after_entry,
        trail_trigger_r=SMC_TRAIL_TRIGGER_R,
        eod_squareoff_time=SMC_EOD_SQUAREOFF_TIME,
        compute_swing_low_trailing_stop=compute_swing_low_trailing_stop,
    )


def _simulate_day(
    entry_tf_candles: list[dict],
    signals: list[dict],
    option_data_by_direction: dict,
    strikes_by_key: dict,
    expiry_str: str,
    day: datetime.date,
    target_rr: float,
) -> list[dict]:
    """Same shape as backtest._simulate_day/orb_backtest._simulate_day - see
    those for the full reasoning. entry_tf_candles stands in for the
    "future_lookup" spot reference, since a signal's own date/entry_price
    already come from the entry-TF confirmation candle."""
    if not signals:
        return []

    entry_tf_lookup = premium_exit.price_lookup(entry_tf_candles)
    T = options_selector._years_to_expiry(expiry_str, as_of=day)

    trades = []
    trades_today = 0

    for signal in signals:
        if trades_today >= SMC_MAX_TRADES_PER_DAY:
            break

        direction = signal["direction"]
        option_data = option_data_by_direction.get(direction) or {}
        if not option_data:
            continue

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

        option = options_selector.select_strike_from_prices(direction, candidate_prices, strikes_by_key, spot, T)
        if option is None:
            continue

        entry_price = option["ltp"]
        option_key = f"NFO:{option['tradingsymbol']}"
        option_candles_all = option_data[option_key]["candles"]
        candles_after_entry = [c for c in option_candles_all if c["date"] > signal["date"]]
        if not candles_after_entry:
            continue

        stop_loss_premium = compute_structure_stop_loss(
            entry_price, option["delta"], signal["entry_price"], signal["structure_level"], SMC_MAX_STOPLOSS_POINTS,
        )
        target_premium = entry_price + target_rr * (entry_price - stop_loss_premium)

        exit_info = _simulate_premium_exit(entry_price, stop_loss_premium, target_premium, candles_after_entry)
        if exit_info is None:
            continue

        points = exit_info["exit_price"] - entry_price

        trades.append({
            "date": str(signal["date"]),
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
            "option_tradingsymbol": option["tradingsymbol"],
            "option_instrument_token": option["instrument_token"],
            "option_delta": option["delta"],
        })
        trades_today += 1

    return trades


def get_day_chart_data(
    kite, date_str: str, bias_timeframe: str, entry_timeframe: str, option_instrument_token: int | None = None,
) -> dict:
    """The NIFTY index's entry-TF chart (signal timing/retest), plus the
    specific option's own candles if a trade row's option_instrument_token
    is given - same purpose as backtest.get_day_chart_data/
    orb_backtest.get_day_chart_data."""
    day = datetime.date.fromisoformat(date_str)
    index = _nifty_index_instrument(kite)
    if not index:
        raise RuntimeError("could not resolve the NIFTY index instrument")

    bias_interval = KITE_INTERVAL_BY_TIMEFRAME.get(bias_timeframe, "15minute")
    entry_interval = KITE_INTERVAL_BY_TIMEFRAME.get(entry_timeframe, "5minute")
    bias_from_day = day - datetime.timedelta(days=SMC_BIAS_LOOKBACK_DAYS)
    bias_candles = _fetch_range_candles(kite, index["instrument_token"], bias_from_day, day, bias_interval)
    entry_candles = _fetch_day_candles(kite, index["instrument_token"], day, entry_interval)

    prev_day = _previous_trading_day(day)
    prior_day_high, prior_day_low = _prior_day_high_low_from_range(bias_candles, prev_day)

    payload = chart_payload(bias_candles, entry_candles, prior_day_high, prior_day_low)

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
    target_rr: float = SMC_TARGET_RR_RATIO,
) -> dict:
    days = min(days, MAX_BACKTEST_DAYS)
    index = _nifty_index_instrument(kite)
    if not index:
        raise RuntimeError("could not resolve the NIFTY index instrument")

    option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=OPTIONS_MIN_DAYS_TO_EXPIRY)
    if not option_meta["expiry"]:
        raise RuntimeError("could not resolve the current option chain")

    bias_interval = KITE_INTERVAL_BY_TIMEFRAME.get(bias_timeframe, "15minute")
    entry_interval = KITE_INTERVAL_BY_TIMEFRAME.get(entry_timeframe, "5minute")
    all_trades = []
    trading_days_with_data = 0

    today = datetime.date.today()
    for offset in range(days, 0, -1):
        day = today - datetime.timedelta(days=offset)
        if day.weekday() >= 5:
            continue

        bias_from_day = day - datetime.timedelta(days=SMC_BIAS_LOOKBACK_DAYS)
        bias_candles = _fetch_range_candles(kite, index["instrument_token"], bias_from_day, day, bias_interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        entry_candles = _fetch_day_candles(kite, index["instrument_token"], day, entry_interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        if len(bias_candles) < 3 or not entry_candles:
            continue
        trading_days_with_data += 1

        prev_day = _previous_trading_day(day)
        prior_day_high, prior_day_low = _prior_day_high_low_from_range(bias_candles, prev_day)

        signals = smc_detection.detect_smc_signals(
            bias_candles, entry_candles, prior_day_high, prior_day_low,
            SMC_EQUAL_LEVEL_TOLERANCE_PCT, SMC_SWEEP_LOOKBACK_CANDLES, SMC_RETEST_WINDOW_CANDLES,
            target_rr=target_rr,
        )
        if not signals:
            continue

        # PCR is advisory only, not a gate - see vwap_strategy's own
        # _check_for_entry_signal / backtest.py's own comment for the full
        # reasoning this mirrors. Recorded alongside each trade for
        # reference (see pcr_bias in _simulate_day), never filters anything.
        bias_series = market_bias.compute_historical_bias_series(kite, day)
        for s in signals:
            s["pcr_bias"] = market_bias.bias_at(bias_series, s["date"])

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
                    entries[key] = {"lookup": premium_exit.price_lookup(candles), "candles": candles}
            option_data_by_direction[direction] = entries

        all_trades.extend(
            _simulate_day(
                entry_candles, signals, option_data_by_direction,
                option_meta["strikes_by_key"], option_meta["expiry"], day, target_rr,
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
        "target_rr": target_rr,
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
