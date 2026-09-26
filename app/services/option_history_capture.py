"""Captures full-day 1-minute candle history for every option VWAP/ORB/SMC
actually entered a real position in, once per calendar day - permanent local
storage that outlives Kite's own retention (Kite only keeps price history
for a CURRENTLY-LISTED weekly contract; once it expires, that history is
gone for good). This has been the single biggest constraint on every
backtest/analysis this session - most real signals from more than about a
week back had no option price data left to simulate against at all. Going
forward, every option this app actually trades gets its own permanent
record here, so future analysis of real past trades isn't limited to
whatever the current week's chain still happens to retain.

Scoped to VWAP/ORB/SMC only (not Straddle/Iron Condor) - those three log
`option.tradingsymbol`/`option.instrument_token` directly on every "entry"
event; Straddle's multi-leg entries don't carry a per-leg instrument_token
at all (see straddle_strategy._enter_legs), which would need a separate
resolution step - left as a future addition rather than adding that
complexity here.

Runs once per calendar day, gated the same way app.services.value_swing
gates its own once-daily scan - well after every strategy's own EOD
square-off (15:15) and the market's own close (15:30), so the day's candles
are complete and stable before being captured.
"""
import asyncio
import datetime
import logging

from app import ist_time, kite_client, state_store
from app.config import (
    OPTION_HISTORY_CAPTURE_TIME,
    OPTION_HISTORY_EVENTS_FETCH_LIMIT,
    OPTION_HISTORY_LOOP_SECONDS,
)

logger = logging.getLogger(__name__)


def _traded_options_today(today_str: str) -> list[dict]:
    """Every {tradingsymbol, instrument_token} that VWAP/ORB/SMC logged a
    real "entry" event for today, deduped by tradingsymbol - a fresh Call
    and Put both traded the same day both get captured independently."""
    events = (
        state_store.get_strategy_signals(limit=OPTION_HISTORY_EVENTS_FETCH_LIMIT)
        + state_store.get_orb_signals(limit=OPTION_HISTORY_EVENTS_FETCH_LIMIT)
        + state_store.get_smc_signals(limit=OPTION_HISTORY_EVENTS_FETCH_LIMIT)
    )
    seen: dict[str, dict] = {}
    for event in events:
        if event.get("event") != "entry":
            continue
        if not event.get("logged_at", "").startswith(today_str):
            continue
        option = event.get("option") or {}
        tradingsymbol = option.get("tradingsymbol")
        instrument_token = option.get("instrument_token")
        if tradingsymbol and instrument_token:
            seen[tradingsymbol] = {"tradingsymbol": tradingsymbol, "instrument_token": instrument_token}
    return list(seen.values())


def capture_option_day_candles(kite, tradingsymbol: str, instrument_token: int, day: datetime.date) -> None:
    from_dt = datetime.datetime.combine(day, datetime.time(9, 15))
    to_dt = datetime.datetime.combine(day, datetime.time(15, 30))
    try:
        candles = kite.historical_data(instrument_token, from_dt, to_dt, "minute")
    except Exception:
        logger.exception("option history capture failed for %s", tradingsymbol)
        return
    if not candles:
        return
    state_store.save_option_day_candles(tradingsymbol, day.isoformat(), candles)


def run_capture(kite) -> None:
    today = ist_time.now_ist().date()
    for option in _traded_options_today(today.isoformat()):
        capture_option_day_candles(kite, option["tradingsymbol"], option["instrument_token"], today)


def _tick() -> None:
    if not kite_client.is_authenticated():
        return
    if not ist_time.is_past_ist_time(OPTION_HISTORY_CAPTURE_TIME):
        return

    today_str = ist_time.now_ist().date().isoformat()
    if state_store.get_option_history_last_capture_date() == today_str:
        return

    try:
        run_capture(kite_client.get_kite())
    finally:
        # Marked done even if run_capture raised - a broken capture retries
        # tomorrow, not every OPTION_HISTORY_LOOP_SECONDS for the rest of today.
        state_store.set_option_history_last_capture_date(today_str)


async def capture_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("option history capture tick failed")
        await asyncio.sleep(OPTION_HISTORY_LOOP_SECONDS)
