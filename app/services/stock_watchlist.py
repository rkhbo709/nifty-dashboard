"""Signal-only stock watchlist: daily-candle technical scan (Golden Cross /
Death Cross on 50-SMA vs 200-SMA, and a near-52-week-low reversal - see
app.services.watchlist_detection for both) across the wide universe (NIFTY
500 + sectors - the same app.services.instruments.wide_universe_instrument_
tokens value_swing.py already uses), no manual stock picking. value_swing's
own fundamentals-screened signals live on their own "Value Swing" tab (see
value_swing.py) - a different universe-narrowing step (P/E and P/B percentile
gate) and its own strategy tag, so this endpoint's signals never mix with it
even though both write into the same stock_signals collection.

Mirrors value_swing.py's own architecture closely (daily-bar, once-per-
calendar-day scan via a Firestore date marker, same stock_signals collection
and outcome-tracking machinery via state_store.log_stock_signal/
get_pending_stock_signals/set_stock_signal_outcome) - the two modules differ
only in which pure detect_signals functions they call and whether there's a
fundamentals gate (value_swing has one, this is purely technical).

2026-08-10 redesign, replacing an earlier version of this module that ran
VWAP/ORB/SMC intraday (1-5m candles, checked every minute) on a manually-
selected NIFTY 50 subset: scanning all ~500 wide-universe symbols on
intraday candles every minute isn't feasible under Kite's historical_data
rate limits (the same constraint that already forced value_swing itself to
scan only once a day), and manual picking meant most of the wide universe
was never actually watched. Golden/death cross and near-low reversal are
both daily-bar signals by nature, so a once-a-day full-universe scan fits.
Deliberately does NOT place any real orders - signal-only, same principle as
value_swing.py.
"""
import asyncio
import datetime
import logging
import time

from app import ist_time, kite_client, state_store
from app.config import WATCHLIST_LOOKBACK_DAYS, WATCHLIST_LOOP_SECONDS, WATCHLIST_RATE_LIMIT_SLEEP_SECONDS
from app.services import fundamentals, instruments, watchlist_detection

logger = logging.getLogger(__name__)

WATCHLIST_STRATEGIES = ("golden_cross", "death_cross", "near_low_reversal")


def _fetch_daily_candles(kite, token: int) -> list[dict]:
    to_dt = ist_time.now_ist()
    from_dt = to_dt - datetime.timedelta(days=WATCHLIST_LOOKBACK_DAYS)
    try:
        return kite.historical_data(token, from_dt, to_dt, "day")
    except Exception:
        logger.exception("stock_watchlist: daily candle fetch failed for token %s", token)
        return []


def _check_pending_outcomes(symbol: str, candles: list[dict], pending_signals: list[dict]) -> None:
    """Same shape as value_swing._check_pending_outcomes, but direction-
    aware - golden/death cross can be either LONG or SHORT, unlike
    value_swing's own LONG-only signal."""
    symbol_signals = [s for s in pending_signals if s["symbol"] == symbol]
    if not symbol_signals:
        return

    for signal in symbol_signals:
        signal_date = signal["date"]
        direction = signal["direction"]
        stop_loss = signal["stop_loss"]
        target = signal["target"]
        entry_price = signal["entry_price"]

        for candle in candles:
            candle_date = str(candle["date"])
            if candle_date <= signal_date:
                continue

            if direction == "LONG":
                stop_hit = candle["low"] <= stop_loss
                target_hit = candle["high"] >= target
            else:
                stop_hit = candle["high"] >= stop_loss
                target_hit = candle["low"] <= target

            if not (stop_hit or target_hit):
                continue

            outcome = "stop_hit" if stop_hit else "target_hit"
            exit_price = stop_loss if stop_hit else target
            points = (exit_price - entry_price) if direction == "LONG" else (entry_price - exit_price)
            state_store.set_stock_signal_outcome(signal["id"], {
                "outcome": outcome,
                "exit_price": exit_price,
                "exit_date": candle_date,
                "points": points,
                "points_pct": (points / entry_price * 100) if entry_price else None,
            })
            break


def _log_new_signals(symbol: str, strategy_name: str, signals: list[dict], fundamentals_row: dict, latest_candle_date) -> None:
    if not signals:
        return
    latest = signals[-1]
    if latest["date"] != latest_candle_date:
        # detect_*'s own scan covers the FULL fetched history (WATCHLIST_
        # LOOKBACK_DAYS, ~420 calendar days), not just today - signals[-1]
        # is only the most recent one found ANYWHERE in that window, which
        # on a symbol with no fresh setup can be months stale (backfill
        # noise, not a live actionable alert). Only log when the latest
        # detected signal actually fired on the most recent candle scanned.
        return
    latest_date_str = str(latest["date"])
    marker_key = f"{symbol}:{strategy_name}"
    if state_store.get_stock_watchlist_marker(marker_key) == latest_date_str:
        return  # already logged this exact signal

    state_store.set_stock_watchlist_marker(marker_key, latest_date_str)
    state_store.log_stock_signal({
        "symbol": symbol, "strategy": strategy_name,
        "direction": latest["direction"],
        "entry_price": latest["entry_price"],
        "stop_loss": latest["stop_loss"],
        "target": latest["target"],
        "date": latest_date_str,
        # Display context only, same fields value_swing.py logs on its own
        # signals - NOT a screen/gate here (unlike value_swing's own
        # fundamentals.screen_by_fundamentals step): every symbol in the
        # wide universe still gets scanned regardless of P/E or P/B, this
        # is purely so the table can show whether a given signal also
        # happens to look cheap or expensive.
        "pe": fundamentals_row.get("pe"), "pb": fundamentals_row.get("pb"),
    })


def process_symbol(symbol: str, candles: list[dict], pending_signals: list[dict], fundamentals_row: dict) -> None:
    latest_candle_date = candles[-1]["date"]

    cross_signals = watchlist_detection.detect_golden_death_cross_signals(candles)
    _log_new_signals(symbol, "golden_cross", [s for s in cross_signals if s["direction"] == "LONG"], fundamentals_row, latest_candle_date)
    _log_new_signals(symbol, "death_cross", [s for s in cross_signals if s["direction"] == "SHORT"], fundamentals_row, latest_candle_date)

    near_low_signals = watchlist_detection.detect_near_low_reversal_signals(candles)
    _log_new_signals(symbol, "near_low_reversal", near_low_signals, fundamentals_row, latest_candle_date)

    _check_pending_outcomes(symbol, candles, pending_signals)


def run_scan(kite) -> None:
    tokens = instruments.wide_universe_instrument_tokens(kite)
    pending_signals = [s for s in state_store.get_pending_stock_signals() if s.get("strategy") in WATCHLIST_STRATEGIES]
    # Same Yahoo-backed, TTL-cached source value_swing.py itself reads -
    # display context only here, not a gate (see _log_new_signals), so a
    # symbol missing P/E/P/B (fundamentals fetch failed, or Yahoo has no
    # data for it) is still scanned and signaled on, just with those two
    # fields left null on the logged event.
    fundamentals_by_symbol = fundamentals.get_cached_fundamentals()

    for symbol, token in tokens.items():
        candles = _fetch_daily_candles(kite, token)
        time.sleep(WATCHLIST_RATE_LIMIT_SLEEP_SECONDS)
        if len(candles) < 2:
            continue
        try:
            process_symbol(symbol, candles, pending_signals, fundamentals_by_symbol.get(symbol, {}))
        except Exception:
            # A larger fan-out than value_swing's own fundamentals-narrowed
            # symbol set (this scans the full wide universe, unfiltered) -
            # one bad symbol shouldn't cost the rest of the day's scan.
            logger.exception("stock_watchlist: scan failed for %s", symbol)


def _tick() -> None:
    if not kite_client.is_authenticated():
        return

    today = ist_time.now_ist().date().isoformat()
    if state_store.get_stock_watchlist_last_scan_date() == today:
        return  # already scanned today - daily-bar signals can't change more than once a day

    try:
        run_scan(kite_client.get_kite())
    finally:
        # Marked done even on a partial/failed scan - same reasoning as
        # value_swing._tick: a broken scan retries tomorrow, not every
        # WATCHLIST_LOOP_SECONDS for the rest of today.
        state_store.set_stock_watchlist_last_scan_date(today)


async def strategy_loop() -> None:
    while True:
        try:
            # _tick() makes blocking kite.historical_data() calls across
            # potentially hundreds of symbols - off the event loop so it
            # can't stall every other request while in flight (see
            # vwap_strategy.strategy_loop's comment for the measured impact
            # this class of bug has).
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("stock watchlist loop failed")
        await asyncio.sleep(WATCHLIST_LOOP_SECONDS)
