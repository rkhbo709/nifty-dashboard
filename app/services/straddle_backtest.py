"""Backtest for the short-premium strategy (app.services.straddle_strategy)
- real historical data, current week only: Kite has no history for expired
weekly contracts, so only the currently-listed week's option chain has any
history at all (the same constraint the VWAP backtest has).

For each day in the window, the market regime is reconstructed AS OF that
day (ADX from NIFTY daily candles ending that day, IV Rank from India VIX
daily candles ending that day) - the same classify_regime() decision the
live strategy makes, just fed historical data for a past day instead of
"now". A day classified "skip" (trending) isn't traded at all; "straddle"
or "iron_condor" is walked forward from market open using the live
strategy's own roll/stop-loss/EOD rules, re-selecting fresh strikes on every
roll from that day's own historical option chain - a day can produce more
than one row here if it rolled.

The future's own candles stand in for the underlying spot/clock (same
approximation used elsewhere in this project).
"""
import datetime
import logging
import time

from app.config import (
    MARKET_REGIME_ADX_HIGH_THRESHOLD,
    MARKET_REGIME_IV_RANK_LOOKBACK_DAYS,
    MARKET_REGIME_IV_RANK_THRESHOLD,
    OPTIONS_MIN_DAYS_TO_EXPIRY,
    STRADDLE_EOD_SQUAREOFF_TIME,
    STRADDLE_ROLL_LOSS_MULTIPLE,
    STRADDLE_STOPLOSS_MULTIPLE,
)
from app.services import indicators, instruments, options_selector
from app.services.backtest import (
    MAX_BACKTEST_DAYS,
    RATE_LIMIT_SLEEP_SECONDS,
    _fetch_day_candles,
    _price_lookup,
    _strikes_within_window,
)
from app.services.market_regime import ADX_LOOKBACK_DAYS
from app.services.vwap_strategy import KITE_INTERVAL_BY_TIMEFRAME

logger = logging.getLogger(__name__)


def _eod_time() -> datetime.time:
    hour, minute = (int(part) for part in STRADDLE_EOD_SQUAREOFF_TIME.split(":"))
    return datetime.time(hour, minute)


def _classify_regime_for_day(kite, future_token: int, vix_token: int | None, day: datetime.date) -> dict:
    """Same decision as market_regime.classify_regime(), reconstructed as of
    a past day rather than "now" - both the ADX and IV Rank lookback windows
    end at that day's market close instead of the current moment."""
    to_dt = datetime.datetime.combine(day, datetime.time(15, 30))

    from_dt = to_dt - datetime.timedelta(days=ADX_LOOKBACK_DAYS)
    try:
        adx_candles = kite.historical_data(future_token, from_dt, to_dt, "day")
    except Exception:
        logger.exception("daily historical_data (ADX) fetch failed for %s", day)
        return {"decision": None}
    if len(adx_candles) < 15:
        return {"decision": None}
    adx = indicators.compute_adx(adx_candles, period=14)[-1]

    if adx >= MARKET_REGIME_ADX_HIGH_THRESHOLD:
        return {"decision": "skip", "adx": adx, "vix": None, "iv_rank": None}

    if not vix_token:
        return {"decision": None, "adx": adx}
    vix_from_dt = to_dt - datetime.timedelta(days=MARKET_REGIME_IV_RANK_LOOKBACK_DAYS)
    try:
        vix_candles = kite.historical_data(vix_token, vix_from_dt, to_dt, "day")
    except Exception:
        logger.exception("daily historical_data (VIX) fetch failed for %s", day)
        return {"decision": None, "adx": adx}
    if not vix_candles:
        return {"decision": None, "adx": adx}

    closes = [c["close"] for c in vix_candles]
    current_vix = closes[-1]
    vix_min, vix_max = min(closes), max(closes)
    iv_rank = 50.0 if vix_max == vix_min else (current_vix - vix_min) / (vix_max - vix_min) * 100

    if iv_rank >= MARKET_REGIME_IV_RANK_THRESHOLD:
        return {"decision": "straddle", "adx": adx, "vix": current_vix, "iv_rank": iv_rank}
    return {"decision": "iron_condor", "adx": adx, "vix": current_vix, "iv_rank": iv_rank}


def _select_atm_pair(candidate_prices: dict, ce_keys: list, pe_keys: list, strikes_by_key: dict, spot: float):
    ce_by_strike = {strikes_by_key[k]["strike"]: k for k in ce_keys if k in candidate_prices}
    pe_by_strike = {strikes_by_key[k]["strike"]: k for k in pe_keys if k in candidate_prices}
    common = set(ce_by_strike) & set(pe_by_strike)
    if not common:
        return None
    atm_strike = min(common, key=lambda s: abs(s - spot))
    return ce_by_strike[atm_strike], pe_by_strike[atm_strike]


def _straddle_select_fn(ce_keys, pe_keys, strikes_by_key):
    def select_fn(candidate_prices, spot, T):
        pair = _select_atm_pair(candidate_prices, ce_keys, pe_keys, strikes_by_key, spot)
        if pair is None:
            return None
        ce_key, pe_key = pair
        return [{"key": ce_key, "transaction_type": "SELL"}, {"key": pe_key, "transaction_type": "SELL"}]
    return select_fn


def _iron_condor_select_fn(ce_keys, pe_keys, strikes_by_key):
    def select_fn(candidate_prices, spot, T):
        result = options_selector.select_iron_condor_strikes(candidate_prices, strikes_by_key, ce_keys, pe_keys, spot, T)
        if result is None:
            return None

        def key_for(meta):
            return f"NFO:{meta['tradingsymbol']}"

        return [
            {"key": key_for(result["short_ce"]), "transaction_type": "SELL"},
            {"key": key_for(result["short_pe"]), "transaction_type": "SELL"},
            {"key": key_for(result["long_ce"]), "transaction_type": "BUY"},
            {"key": key_for(result["long_pe"]), "transaction_type": "BUY"},
        ]
    return select_fn


def _simulate_day(future_candles: list[dict], price_lookups: dict, select_fn, T: float, eod: datetime.time) -> list[dict]:
    """select_fn(candidate_prices, spot, T) -> list of {"key",
    "transaction_type"} or None - generalizes across the straddle (2 legs)
    and Iron Condor (4 legs), since cost is always net (SELL leg prices
    minus BUY leg prices, matching the live strategy's convention)."""
    if len(future_candles) < 2:
        return []

    def net_cost(chosen, prices):
        return sum(prices[c["key"]] * (1 if c["transaction_type"] == "SELL" else -1) for c in chosen)

    legs_out = []
    idx = 0

    while idx < len(future_candles) - 1:
        entry_candle = future_candles[idx]
        spot = entry_candle["close"]
        candidate_prices = {
            key: price
            for key, lookup in price_lookups.items()
            if (price := lookup(entry_candle["date"])) is not None
        }

        chosen = select_fn(candidate_prices, spot, T)
        if chosen is None:
            break

        entry_credit = net_cost(chosen, candidate_prices)

        exit_info = None
        for candle in future_candles[idx + 1:]:
            prices = {c["key"]: price_lookups[c["key"]](candle["date"]) for c in chosen}
            if any(v is None for v in prices.values()):
                continue
            cost = net_cost(chosen, prices)
            if cost >= entry_credit * STRADDLE_STOPLOSS_MULTIPLE:
                exit_info = {"candle": candle, "cost": cost, "reason": "stop_loss"}
                break
            if cost >= entry_credit * STRADDLE_ROLL_LOSS_MULTIPLE:
                exit_info = {"candle": candle, "cost": cost, "reason": "roll"}
                break
            if candle["date"].time() >= eod:
                exit_info = {"candle": candle, "cost": cost, "reason": "eod_squareoff"}
                break

        if exit_info is None:
            last = future_candles[-1]
            prices = {c["key"]: price_lookups[c["key"]](last["date"]) for c in chosen}
            if any(v is None for v in prices.values()):
                break
            exit_info = {"candle": last, "cost": net_cost(chosen, prices), "reason": "eod_squareoff"}

        legs_out.append({
            "entry_time": str(entry_candle["date"]),
            "exit_time": str(exit_info["candle"]["date"]),
            "entry_credit": entry_credit,
            "exit_cost": exit_info["cost"],
            "points": entry_credit - exit_info["cost"],
            "reason": exit_info["reason"],
        })

        if exit_info["reason"] in ("stop_loss", "eod_squareoff"):
            break

        idx = next(
            (i for i, c in enumerate(future_candles) if c["date"] == exit_info["candle"]["date"]),
            len(future_candles) - 1,
        )

    return legs_out


def run_backtest(kite, timeframe: str, days: int) -> dict:
    days = min(days, MAX_BACKTEST_DAYS)
    future = instruments.current_nifty_future(kite)
    if not future:
        raise RuntimeError("could not resolve the current NIFTY future contract")

    option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=OPTIONS_MIN_DAYS_TO_EXPIRY)
    if not option_meta["expiry"]:
        raise RuntimeError("could not resolve the current option chain")

    ce_keys = option_meta["by_type"].get("CE", [])
    pe_keys = option_meta["by_type"].get("PE", [])
    strikes_by_key = option_meta["strikes_by_key"]
    vix_token = instruments.vix_instrument_token(kite)

    interval = KITE_INTERVAL_BY_TIMEFRAME.get(timeframe, "5minute")
    eod = _eod_time()
    all_legs = []
    trading_days_with_data = 0
    skipped_days = 0

    today = datetime.date.today()
    for offset in range(days, 0, -1):
        day = today - datetime.timedelta(days=offset)
        if day.weekday() >= 5:  # skip weekends; holidays just come back with <2 candles
            continue

        future_candles = _fetch_day_candles(kite, future["instrument_token"], day, interval)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        if len(future_candles) < 2:
            continue
        trading_days_with_data += 1

        regime = _classify_regime_for_day(kite, future["instrument_token"], vix_token, day)
        time.sleep(RATE_LIMIT_SLEEP_SECONDS)
        if regime["decision"] in (None, "skip"):
            skipped_days += 1
            continue

        # Every common CE/PE strike's candles for the day - needed either
        # way, since a straddle's ATM pair or a condor's short+wing strikes
        # can shift within the day (a roll re-selects fresh). Narrowed to a
        # window around the day's own traded range (see
        # backtest.STRIKE_WINDOW_POINTS) rather than the full chain - an ATM
        # pair or a short strike plus a 2-strike wing is never far from
        # spot, so this skips fetching the (mostly irrelevant) deep ITM/OTM
        # ends of a ~100+ strike chain.
        day_low = min(c["low"] for c in future_candles)
        day_high = max(c["high"] for c in future_candles)
        candidate_keys = _strikes_within_window(ce_keys + pe_keys, strikes_by_key, day_low, day_high)
        price_lookups = {}
        for key in candidate_keys:
            token = strikes_by_key[key]["instrument_token"]
            candles = _fetch_day_candles(kite, token, day, interval)
            time.sleep(RATE_LIMIT_SLEEP_SECONDS)
            if candles:
                price_lookups[key] = _price_lookup(candles)

        T = options_selector._years_to_expiry(option_meta["expiry"], as_of=day)
        select_fn = (
            _straddle_select_fn(ce_keys, pe_keys, strikes_by_key) if regime["decision"] == "straddle"
            else _iron_condor_select_fn(ce_keys, pe_keys, strikes_by_key)
        )

        legs = _simulate_day(future_candles, price_lookups, select_fn, T, eod)
        for leg in legs:
            leg["trade_date"] = day.isoformat()
            leg["structure"] = regime["decision"]
        all_legs.extend(legs)

    wins = [leg for leg in all_legs if leg["points"] > 0]
    losses = [leg for leg in all_legs if leg["points"] <= 0]

    equity_curve = []
    running = 0.0
    for leg in all_legs:
        running += leg["points"]
        equity_curve.append(running)

    return {
        "timeframe": timeframe,
        "days": days,
        "trading_days_with_data": trading_days_with_data,
        "skipped_days": skipped_days,
        "expiry": option_meta["expiry"],
        "expiry_type": option_meta["expiry_type"],
        "total_trades": len(all_legs),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": (len(wins) / len(all_legs) * 100) if all_legs else None,
        "total_points": sum(leg["points"] for leg in all_legs),
        "avg_win": (sum(leg["points"] for leg in wins) / len(wins)) if wins else None,
        "avg_loss": (sum(leg["points"] for leg in losses) / len(losses)) if losses else None,
        "trades": all_legs,
        "equity_curve": equity_curve,
    }
