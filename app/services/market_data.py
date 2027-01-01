"""Background refresh loop + in-memory cache for quotes. Safe to keep in
process memory (not Firestore) because Cloud Run runs this app with
max-instances=1: there's only ever one cache to keep warm, and losing it on
a restart just means the next refresh tick repopulates it within seconds.
"""
import asyncio
import logging
import time

from app import kite_client
from app.config import CREDIT_MIN_DAYS_TO_EXPIRY, MARKET_DATA_REFRESH_SECONDS, NIFTY_INDEX_KEY, OPTIONS_MIN_DAYS_TO_EXPIRY, STRADDLE_MIN_DAYS_TO_EXPIRY
from app.services import instruments

logger = logging.getLogger(__name__)

_cache: dict = {
    "equity_quotes": {},
    "wide_equity_quotes": {},
    "option_quotes": {},
    "option_meta": {},
    "weekly_option_quotes": {},
    "weekly_option_meta": {},
    "rolled_forward_option_quotes": {},
    "rolled_forward_option_meta": {},
    "credit_option_quotes": {},
    "credit_option_meta": {},
    "straddle_option_quotes": {},
    "straddle_option_meta": {},
    "commodity_quotes": {},
    "updated_at": None,
    "option_cache_time": 0,
}

VIX_KEY = "NSE:INDIA VIX"
SENSEX_KEY = "BSE:SENSEX"
BANKNIFTY_KEY = "NSE:NIFTY BANK"
# Kite's MCX instrument "name" field for each commodity the market overview's
# tiles want - see instruments.current_mcx_future for how each resolves to
# an actual (expiry-coded) tradingsymbol.
MCX_COMMODITY_NAMES = ["GOLD", "CRUDEOIL"]


def get_cache() -> dict:
    return _cache


def refresh_option_data_once(kite) -> None:
    """Fetch option data on-demand (called by market_overview when cache is empty)."""
    try:
        option_meta = instruments.nearest_expiry_nifty_options(kite)
        _cache["option_meta"] = option_meta
        if option_meta.get("keys"):
            _cache["option_quotes"] = kite.quote(option_meta["keys"])
        else:
            _cache["option_quotes"] = {}
        _cache["option_cache_time"] = time.time()
    except Exception as e:
        logger.error(f"Failed to refresh option data on-demand: {e}")


def _refresh_once() -> None:
    # Initialize all option_meta variables upfront to avoid UnboundLocalError
    option_meta = {}
    weekly_option_meta = {}
    rolled_forward_option_meta = {}
    credit_option_meta = {}
    straddle_option_meta = {}

    try:
        kite = kite_client.get_kite()
        if not kite_client.is_authenticated():
            return

        # Update market signals (ORB and swing breakout tracking) before fetching quotes
        # so that when quotes arrive, signals are based on the same pricing snapshot
        try:
            from app.services import market_signals
            market_signals.update_market_signals()
        except Exception as e:
            logger.error(f"Failed to update market signals: {e}")

        # Update multi-timeframe signals (FVG detection, swings, order flow)
        try:
            from app.services import multi_timeframe_signals
            multi_timeframe_signals.update_multi_timeframe_signals()
        except Exception as e:
            logger.error(f"Failed to update multi-timeframe signals: {e}")

        # Batch the index quote in with the 50 constituents - one extra key in a
        # call that already fetches 50, so contribution math gets the current
        # index level for free.
        equity_keys = instruments.nifty50_instrument_keys() + [NIFTY_INDEX_KEY]

        # Also batch in the current NIFTY future's quote (used for the VWAP
        # strategy's stop-loss/EOD position monitoring) - same trick, one more
        # key in a call that already fetches 51.
        try:
            future = instruments.current_nifty_future(kite)
            if future:
                equity_keys = equity_keys + [f"NFO:{future['tradingsymbol']}"]
        except Exception:
            pass

        # India VIX (market overview's Fear/Greed gauge), BSE Sensex, and Bank
        # Nifty (its own tile + the header ticker) - all plain live quotes, no
        # expiry resolution needed, so just three more keys in the same batched
        # call.
        equity_keys = equity_keys + [VIX_KEY, SENSEX_KEY, BANKNIFTY_KEY]

        _cache["equity_quotes"] = kite.quote(equity_keys)
    except Exception as e:
        logger.error(f"Failed to refresh equity quotes: {e}")
        _cache["equity_quotes"] = {}
        return  # Stop early if we can't even get equity quotes

    # Gold/Crude (MCX) - unlike VIX/Sensex these need resolving to an actual
    # expiry-coded tradingsymbol first (see instruments.current_mcx_future),
    # so they're a separate small quote call rather than a plain key.
    try:
        commodity_keys = []
        for name in MCX_COMMODITY_NAMES:
            try:
                future = instruments.current_mcx_future(kite, name)
                if future:
                    commodity_keys.append(f"MCX:{future['tradingsymbol']}")
            except Exception:
                pass
        _cache["commodity_quotes"] = kite.quote(commodity_keys) if commodity_keys else {}
    except Exception as e:
        logger.error(f"Failed to refresh commodity quotes: {e}")
        _cache["commodity_quotes"] = {}

    # NIFTY 500 + sectoral breadth's wider universe (507 symbols) - over
    # Kite's ~500-per-call quote limit, so batched into 2 calls and merged.
    try:
        wide_equity_quotes = {}
        for batch in instruments.wide_universe_instrument_key_batches():
            wide_equity_quotes.update(kite.quote(batch))
        _cache["wide_equity_quotes"] = wide_equity_quotes
    except Exception as e:
        logger.error(f"Failed to refresh wide equity quotes: {e}")
        _cache["wide_equity_quotes"] = {}

    try:
        option_meta = instruments.nearest_expiry_nifty_options(kite)
        _cache["option_meta"] = option_meta
        if option_meta["keys"]:
            # kite.quote() accepts up to ~500 instruments per call; a single
            # expiry's CE+PE contracts (~40-100) fit comfortably in one call.
            _cache["option_quotes"] = kite.quote(option_meta["keys"])
        else:
            _cache["option_quotes"] = {}
    except Exception as e:
        logger.error(f"Failed to refresh option quotes: {e}")
        option_meta = {}
        _cache["option_meta"] = {}
        _cache["option_quotes"] = {}

    # The max Call/Put OI chart wants the nearest *weekly* contract
    # specifically, which is usually (but not always - expiry week itself,
    # or a stretch with no weekly listed) the same contract as "nearest
    # expiry" above. Skip the second kite.quote() call when they're the same
    # expiry - reuse what was just fetched instead of doubling the request.
    if option_meta.get("expiry"):  # Only proceed if we have a valid option_meta
        try:
            weekly_option_meta = instruments.nearest_weekly_expiry_nifty_options(kite)
            _cache["weekly_option_meta"] = weekly_option_meta
            if weekly_option_meta["expiry"] == option_meta["expiry"]:
                _cache["weekly_option_quotes"] = _cache["option_quotes"]
            elif weekly_option_meta["keys"]:
                _cache["weekly_option_quotes"] = kite.quote(weekly_option_meta["keys"])
            else:
                _cache["weekly_option_quotes"] = {}
        except Exception as e:
            logger.error(f"Failed to refresh weekly option quotes: {e}")
            _cache["weekly_option_meta"] = {}
            _cache["weekly_option_quotes"] = {}
    else:
        _cache["weekly_option_meta"] = {}
        _cache["weekly_option_quotes"] = {}

    # Every strategy that opens a NEW options position (VWAP, ORB, SMC,
    # Straddle/Iron Condor) rolls forward past a soon-to-expire contract
    # (see OPTIONS_MIN_DAYS_TO_EXPIRY) - usually the same expiry as "nearest
    # overall" above (most days), so reuse those quotes; only fetches
    # separately on/near expiry day itself. Also doubles as the fallback
    # quote source for monitoring an already-open position that was itself
    # opened on a rolled-forward contract (see each strategy's
    # _current_option_price).
    if option_meta.get("expiry"):  # Only proceed if we have a valid option_meta
        try:
            rolled_forward_option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=OPTIONS_MIN_DAYS_TO_EXPIRY)
            _cache["rolled_forward_option_meta"] = rolled_forward_option_meta
            if rolled_forward_option_meta["expiry"] == option_meta["expiry"]:
                _cache["rolled_forward_option_quotes"] = _cache["option_quotes"]
            elif rolled_forward_option_meta["keys"]:
                _cache["rolled_forward_option_quotes"] = kite.quote(rolled_forward_option_meta["keys"])
            else:
                _cache["rolled_forward_option_quotes"] = {}
        except Exception as e:
            logger.error(f"Failed to refresh rolled forward option quotes: {e}")
            _cache["rolled_forward_option_meta"] = {}
            _cache["rolled_forward_option_quotes"] = {}
    else:
        _cache["rolled_forward_option_meta"] = {}
        _cache["rolled_forward_option_quotes"] = {}

    # The credit spread strategy deliberately trades NEXT week's contract
    # (see CREDIT_MIN_DAYS_TO_EXPIRY - a much higher threshold than
    # OPTIONS_MIN_DAYS_TO_EXPIRY above), so it can't share
    # rolled_forward_option_quotes: that cache only rolls forward right at
    # the tail end of a week and would otherwise still point at the CURRENT
    # week's chain for most of it. This is the one chain
    # vwap_credit_strategy.py reads from throughout - entry selection, the
    # OI-level snapshot, and ongoing position monitoring - so it stays
    # consistent across a multi-day hold regardless of what the other two
    # caches above are doing.
    if option_meta.get("expiry"):  # Only proceed if we have a valid option_meta
        try:
            credit_option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=CREDIT_MIN_DAYS_TO_EXPIRY)
            _cache["credit_option_meta"] = credit_option_meta
            if credit_option_meta["expiry"] == option_meta["expiry"]:
                _cache["credit_option_quotes"] = _cache["option_quotes"]
            elif credit_option_meta["expiry"] == rolled_forward_option_meta.get("expiry"):
                _cache["credit_option_quotes"] = _cache["rolled_forward_option_quotes"]
            elif credit_option_meta["keys"]:
                _cache["credit_option_quotes"] = kite.quote(credit_option_meta["keys"])
            else:
                _cache["credit_option_quotes"] = {}
        except Exception as e:
            logger.error(f"Failed to refresh credit option quotes: {e}")
            _cache["credit_option_meta"] = {}
            _cache["credit_option_quotes"] = {}
    else:
        _cache["credit_option_meta"] = {}
        _cache["credit_option_quotes"] = {}

    # Iron Condor also deliberately trades a further-dated contract
    # (STRADDLE_MIN_DAYS_TO_EXPIRY), for the same real multi-day-hold theta
    # reasoning as credit_option_quotes above - a dedicated constant/cache
    # rather than literally sharing credit's, so the two strategies' expiry
    # choice stays independently tunable even though they usually resolve to
    # the same contract in practice.
    if option_meta.get("expiry"):  # Only proceed if we have a valid option_meta
        try:
            straddle_option_meta = instruments.nearest_expiry_nifty_options(kite, min_days_to_expiry=STRADDLE_MIN_DAYS_TO_EXPIRY)
            _cache["straddle_option_meta"] = straddle_option_meta
            if straddle_option_meta["expiry"] == option_meta["expiry"]:
                _cache["straddle_option_quotes"] = _cache["option_quotes"]
            elif straddle_option_meta["expiry"] == rolled_forward_option_meta.get("expiry"):
                _cache["straddle_option_quotes"] = _cache["rolled_forward_option_quotes"]
            elif straddle_option_meta["expiry"] == credit_option_meta.get("expiry"):
                _cache["straddle_option_quotes"] = _cache["credit_option_quotes"]
            elif straddle_option_meta["keys"]:
                _cache["straddle_option_quotes"] = kite.quote(straddle_option_meta["keys"])
            else:
                _cache["straddle_option_quotes"] = {}
        except Exception as e:
            logger.error(f"Failed to refresh straddle option quotes: {e}")
            _cache["straddle_option_meta"] = {}
            _cache["straddle_option_quotes"] = {}
    else:
        _cache["straddle_option_meta"] = {}
        _cache["straddle_option_quotes"] = {}

    _cache["updated_at"] = time.time()


async def refresh_loop() -> None:
    # Wait for service to fully initialize before starting market data refresh
    await asyncio.sleep(5)

    consecutive_failures = 0
    while True:
        try:
            # _refresh_once() makes several blocking kite.quote()/
            # historical_data() calls - run it off the event loop so it
            # can't stall every other request (dashboard polling, other
            # strategies' HTTP endpoints) while it's in flight. Real,
            # measured impact: this refresh alone was seen blocking the
            # whole app for multiple seconds at a time before this fix.
            # Add a timeout to prevent Kite API hangs from blocking indefinitely.
            await asyncio.wait_for(asyncio.to_thread(_refresh_once), timeout=45)
            consecutive_failures = 0  # Reset on success
        except asyncio.TimeoutError:
            logger.error("market data refresh timed out after 45 seconds")
            consecutive_failures += 1
        except Exception as e:
            logger.exception(f"market data refresh failed: {e}")
            consecutive_failures += 1

        # If 3 consecutive failures, back off to avoid spamming logs
        if consecutive_failures >= 3:
            await asyncio.sleep(MARKET_DATA_REFRESH_SECONDS * 3)
        else:
            await asyncio.sleep(MARKET_DATA_REFRESH_SECONDS)
