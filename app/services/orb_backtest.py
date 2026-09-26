"""On-demand backtest of the ORB (Opening Range Breakout) strategy
(app.services.orb_strategy) - structurally identical to app.services.backtest
(the VWAP backtest): signal timing is detected on the current NIFTY future's
candles, the strike is freshly re-selected per signal from that day's own
historical option chain, and the exit walk (_simulate_premium_exit's shape,
now shared via app.services.premium_exit) runs entirely on the selected
option's own candles. The only real difference from backtest.py is which
pure signal-detection function feeds the simulation
(orb_strategy.detect_orb_signals instead of vwap_strategy.detect_signals) and
which config constants govern the exit (ORB_* instead of STRATEGY_*) - see
backtest.py's own module docstring for the shared reasoning this doesn't
repeat.
"""
import datetime
import logging
import time

from app.config import (
    OPTIONS_MIN_DAYS_TO_EXPIRY,
    ORB_EOD_SQUAREOFF_TIME,
    ORB_MAX_STOPLOSS_POINTS,
    ORB_MAX_TRADES_PER_DAY,
    ORB_STOPLOSS_BUFFER_POINTS,
    ORB_TARGET_RR_RATIO,
    ORB_TRAIL_TRIGGER_R,
    ORB_VOLUME_SURGE_MULTIPLIER,
)
from app.services import instruments, market_bias, options_selector, premium_exit
from app.services.orb_strategy import KITE_INTERVAL_BY_TIMEFRAME, chart_payload
from app.services.orb_strategy import detect_orb_signals
from app.services.vwap_strategy import compute_premium_stop_loss, compute_swing_low_trailing_stop

logger = logging.getLogger(__name__)

RATE_LIMIT_SLEEP_SECONDS = 0.34
MAX_BACKTEST_DAYS = 60
STRIKE_WINDOW_POINTS = 1000


def _strikes_within_window(keys: list[str], strikes_by_key: dict, low: float, high: float) -> list[str]:
    lo, hi = low - STRIKE_WINDOW_POINTS, high + STRIKE_WINDOW_POINTS
    return [k for k in keys if lo <= strikes_by_key[k]["strike"] <= hi]


def _fetch_day_candles(kite, token: int, day: datetime.date, interval: str) -> list[dict]:
    return premium_exit.fetch_day_candles(kite, token, day, interval)


def _simulate_premium_exit(entry_premium, stop_loss_premium, target_premium, candles_after_entry):
    return premium_exit.simulate_premium_exit(
        entry_premium, stop_loss_premium, target_premium, candles_after_entry,
        trail_trigger_r=ORB_TRAIL_TRIGGER_R,
        eod_squareoff_time=ORB_EOD_SQUAREOFF_TIME,
        compute_swing_low_trailing_stop=compute_swing_low_trailing_stop,
    )


def _simulate_day(
    future_candles: list[dict],
    signals: list[dict],
    option_data_by_direction: dict,
    strikes_by_key: dict,
    expiry_str: str,
    day: datetime.date,
    target_rr: float,
) -> list[dict]:
    """Identical structure to backtest._simulate_day - see that module for
    the full reasoning. option_data_by_direction is {"LONG": {key:
    {"lookup", "candles"}}, "SHORT": {...}} for whichever directions this
    day's signals actually need."""
    if len(future_candles) < 2 or not signals:
        return []

    future_lookup = premium_exit.price_lookup(future_candles)
    T = options_selector._years_to_expiry(expiry_str, as_of=day)

    trades = []
    trades_today = 0

    for signal in signals:
        if trades_today >= ORB_MAX_TRADES_PER_DAY:
            break

        direction = signal["direction"]
        option_data = option_data_by_direction.get(direction) or {}
        if not option_data:
            continue

        spot = future_lookup(signal["date"])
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
        candles_up_to_entry = [c for c in option_candles_all if c["date"] <= signal["date"]]
        candles_after_entry = [c for c in option_candles_all if c["date"] > signal["date"]]
        if not candles_after_entry:
            continue

        swing_low = min((c["low"] for c in candles_up_to_entry), default=None)
        stop_loss_premium = compute_premium_stop_loss(entry_price, swing_low, ORB_MAX_STOPLOSS_POINTS)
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


def get_day_chart_data(kite, date_str: str, timeframe: str, option_instrument_token: int | None = None) -> dict:
    """Identical purpose to backtest.get_day_chart_data - the FUTURE's chart
    (signal timing), plus the specific option's own candles/swing-low/high
    if a trade row's option_instrument_token is given."""
    day = datetime.date.fromisoformat(date_str)
    future = instruments.current_nifty_future(kite)
    if not future:
        raise RuntimeError("could not resolve the current NIFTY future contract")

    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "5minute")
    candles = _fetch_day_candles(kite, future["instrument_token"], day, interval)
    payload = chart_payload(candles)

    if option_instrument_token:
        option_candles = _fetch_day_candles(kite, option_instrument_token, day, interval)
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
    timeframe: str,
    days: int,
    volume_surge_multiplier: float = ORB_VOLUME_SURGE_MULTIPLIER,
    stoploss_buffer: float = ORB_STOPLOSS_BUFFER_POINTS,
    target_rr: float = ORB_TARGET_RR_RATIO,
) -> dict:
    days = min(days, MAX_BACKTEST_DAYS)
    future = instruments.current_nifty_future(kite)
    if not future:
        raise RuntimeError("could not resolve the current NIFTY future contract")

    option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=OPTIONS_MIN_DAYS_TO_EXPIRY)
    if not option_meta["expiry"]:
        raise RuntimeError("could not resolve the current option chain")

    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "5minute")
    all_trades = []
    trading_days_with_data = 0

    today = datetime.date.today()
    for offset in range(days, 0, -1):
        day = today - datetime.timedelta(days=offset)
        if day.weekday() >= 5:
            continue

        future_candles = _fetch_day_candles(kite, future["instrument_token"], day, interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        if len(future_candles) < 2:
            continue
        trading_days_with_data += 1

        signals = detect_orb_signals(
            future_candles,
            stoploss_buffer=stoploss_buffer,
            target_rr=target_rr,
            volume_surge_multiplier=volume_surge_multiplier,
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

        day_low = min(c["low"] for c in future_candles)
        day_high = max(c["high"] for c in future_candles)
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
                candles = _fetch_day_candles(kite, token, day, interval)
                time.sleep(RATE_LIMIT_SLEEP_SECONDS)
                if candles:
                    entries[key] = {"lookup": premium_exit.price_lookup(candles), "candles": candles}
            option_data_by_direction[direction] = entries

        all_trades.extend(
            _simulate_day(
                future_candles, signals, option_data_by_direction,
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
        "timeframe": timeframe,
        "days": days,
        "trading_days_with_data": trading_days_with_data,
        "volume_surge_multiplier": volume_surge_multiplier,
        "stoploss_buffer": stoploss_buffer,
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
