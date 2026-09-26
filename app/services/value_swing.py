"""Value-swing scanner: fundamental screen (app.services.fundamentals) +
daily-candle technical signal (app.services.value_swing_detection) across
the wide universe (NIFTY 500 + sector members) - signal-only, no real
orders, same underlying principle as app.services.stock_watchlist but
LONG-only, daily-bar, and running once per calendar day rather than every
tick: a full scan means one fundamentals fetch plus a rate-limited Kite
historical_data() call per symbol that passes the screen - real work across
potentially hundreds of symbols, not something to repeat every minute, and
daily-bar signals can't change more than once a day anyway.

Signals are logged into the SAME Firestore collection/outcome-tracking
machinery app.services.stock_watchlist already built (state_store.
log_stock_signal/get_pending_stock_signals/set_stock_signal_outcome, marker
key "{symbol}:value_swing") - the existing Stock Watchlist tab/table already
knows how to render any strategy tagged this way.
"""
import asyncio
import datetime
import logging
import time

from app import ist_time, kite_client, state_store
from app.config import (
    VALUE_SWING_LOOKBACK_DAYS,
    VALUE_SWING_LOOP_SECONDS,
    VALUE_SWING_PB_PERCENTILE,
    VALUE_SWING_PE_PERCENTILE,
    VALUE_SWING_RATE_LIMIT_SLEEP_SECONDS,
)
from app.services import fundamentals, instruments, value_swing_detection

logger = logging.getLogger(__name__)


def _fetch_daily_candles(kite, token: int) -> list[dict]:
    to_dt = ist_time.now_ist()
    from_dt = to_dt - datetime.timedelta(days=VALUE_SWING_LOOKBACK_DAYS)
    try:
        return kite.historical_data(token, from_dt, to_dt, "day")
    except Exception:
        logger.exception("value_swing: daily candle fetch failed for token %s", token)
        return []


def _check_pending_outcomes(symbol: str, candles: list[dict], pending_signals: list[dict]) -> None:
    """Same shape as stock_watchlist._check_pending_outcomes - scans candles
    strictly after each pending signal's own bar for the first one that
    touches its target or stop-loss, stop winning a same-bar tie. Timeframe-
    agnostic (works identically on daily bars), so this is a near-duplicate
    kept local rather than importing a same-purpose private helper across
    modules."""
    symbol_signals = [s for s in pending_signals if s["symbol"] == symbol]
    if not symbol_signals:
        return

    for signal in symbol_signals:
        signal_date = signal["date"]
        stop_loss = signal["stop_loss"]
        target = signal["target"]
        entry_price = signal["entry_price"]

        for candle in candles:
            candle_date = str(candle["date"])
            if candle_date <= signal_date:
                continue

            stop_hit = candle["low"] <= stop_loss
            target_hit = candle["high"] >= target
            if not (stop_hit or target_hit):
                continue

            outcome = "stop_hit" if stop_hit else "target_hit"
            exit_price = stop_loss if stop_hit else target
            points = exit_price - entry_price  # LONG-only
            state_store.set_stock_signal_outcome(signal["id"], {
                "outcome": outcome,
                "exit_price": exit_price,
                "exit_date": candle_date,
                "points": points,
                "points_pct": (points / entry_price * 100) if entry_price else None,
            })
            break


def run_scan(kite) -> None:
    fundamentals_by_symbol = fundamentals.get_cached_fundamentals()
    if not fundamentals_by_symbol:
        logger.warning("value_swing: no fundamentals available - skipping today's scan")
        return

    screened = fundamentals.screen_by_fundamentals(
        fundamentals_by_symbol, VALUE_SWING_PE_PERCENTILE, VALUE_SWING_PB_PERCENTILE,
    )
    if not screened:
        return

    tokens = instruments.wide_universe_instrument_tokens(kite)
    pending_signals = [s for s in state_store.get_pending_stock_signals() if s.get("strategy") == "value_swing"]

    for symbol in screened:
        token = tokens.get(symbol)
        if not token:
            continue

        candles = _fetch_daily_candles(kite, token)
        time.sleep(VALUE_SWING_RATE_LIMIT_SLEEP_SECONDS)
        if len(candles) < 2:
            continue

        signals = value_swing_detection.detect_signals(candles)
        if signals:
            latest = signals[-1]
            latest_date_str = str(latest["date"])
            marker_key = f"{symbol}:value_swing"
            if state_store.get_stock_watchlist_marker(marker_key) != latest_date_str:
                state_store.set_stock_watchlist_marker(marker_key, latest_date_str)
                f = fundamentals_by_symbol.get(symbol, {})
                state_store.log_stock_signal({
                    "symbol": symbol, "strategy": "value_swing",
                    "direction": latest["direction"],
                    "entry_price": latest["entry_price"],
                    "stop_loss": latest["stop_loss"],
                    "target": latest["target"],
                    "date": latest_date_str,
                    "pe": f.get("pe"), "pb": f.get("pb"),
                })

        _check_pending_outcomes(symbol, candles, pending_signals)


def _tick() -> None:
    if not kite_client.is_authenticated():
        return

    today = ist_time.now_ist().date().isoformat()
    if state_store.get_value_swing_last_scan_date() == today:
        return  # already scanned today - daily-bar signals can't change more than once a day

    try:
        run_scan(kite_client.get_kite())
    finally:
        # Marked done even on a partial/failed scan - a broken scan retries
        # tomorrow, not every VALUE_SWING_LOOP_SECONDS for the rest of today
        # (the whole point of the once-a-day gate is to bound how much
        # rate-limited Kite work this does).
        state_store.set_value_swing_last_scan_date(today)


async def scan_loop() -> None:
    while True:
        try:
            # _tick() makes blocking kite.historical_data() calls (and,
            # inside run_scan, real Yahoo/Kite network calls across
            # potentially hundreds of symbols) - off the event loop so it
            # can't stall every other request while in flight (see
            # vwap_strategy.strategy_loop's comment for the measured impact
            # this class of bug has).
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("value swing scan failed")
        await asyncio.sleep(VALUE_SWING_LOOP_SECONDS)
