"""Background refresh loop + in-memory cache for Stoxkart's own option-chain
quotes, plus feeding stoxkart_candles its own NIFTY future ticks - the
option premiums Stoxkart will actually fill orders at (rolled forward the
same CREDIT_MIN_DAYS_TO_EXPIRY number of days Credit Spread's signal side
uses, for real theta runway on a multi-day hold), and the future's own
last_price/volume, sampled every tick so stoxkart_candles can build real
OHLCV candles from them.

2026-09-06: the mirrored Credit Spread strategy no longer depends on Kite
for signal detection at all - it used to reuse Kite's own candles (Stoxkart
has no historical candle API to build them from directly), but Kite's login
lapsing repeatedly made that dependency the actual operational bottleneck.
This module now feeds app.services.stoxkart_candles instead, so the whole
strategy only needs Stoxkart's own session to be current.

In-memory, not Firestore, same reasoning as market_data.py - this process
is the only consumer and a restart just means the next tick repopulates it
(candle history is the one exception - see stoxkart_candles' own docstring
for why losing a day's accumulated candles on restart is an acceptable,
self-healing gap, not data corruption).
"""
import asyncio
import logging

from app import stoxkart_client
from app.config import CREDIT_BIAS_TIMEFRAME, CREDIT_ENTRY_TIMEFRAME, CREDIT_MIN_DAYS_TO_EXPIRY, MARKET_DATA_REFRESH_SECONDS
from app.services import stoxkart_candles, stoxkart_instruments

logger = logging.getLogger(__name__)

# Docs only confirm /quotes (full depth) and /quotes/ohlc accept "up to 50
# instruments" - /quotes/ltp's own limit isn't documented, so this borrows
# the same conservative batch size rather than assuming unlimited.
QUOTE_BATCH_SIZE = 50

_cache: dict = {
    "credit_option_quotes": {},
    "credit_option_meta": {},
    # NIFTY future's own last traded price - used as the spot proxy for
    # Black-Scholes pricing (see stoxkart_credit_strategy) now that Kite's
    # index quote is no longer a dependency. A near-dated future trades
    # very close to spot (small cost-of-carry gap) - close enough for the
    # same delta/IV math Kite's side used, without a second live index feed.
    "future_last_price": None,
    "updated_at": None,
}


def get_cache() -> dict:
    return _cache


def _fetch_ltp_batch(tokens: list[str]) -> dict:
    """token -> {"last_price": float}, keyed to match
    stoxkart_instruments' "NFO:<token>" key convention. Confirmed live
    2026-09-01: /quotes/ltp can return an entry with an EMPTY "token" field
    and a zero price for a token it has no data for, rather than just
    omitting it or erroring - skip those rather than caching a bogus
    "NFO:" key with a fake zero price that would look like a real quote."""
    quotes = {}
    for i in range(0, len(tokens), QUOTE_BATCH_SIZE):
        batch = tokens[i:i + QUOTE_BATCH_SIZE]
        data = stoxkart_client.post("/quotes/ltp", {"exchange": "NFO", "tokens": batch}) or []
        for item in data:
            token = item.get("token")
            if not token:
                continue
            quotes[f"NFO:{token}"] = {"last_price": float(item["last_trade_price"])}
    return quotes


def _fetch_future_tick(token: str) -> tuple[float, float] | None:
    """(last_price, cumulative day volume so far) for the NIFTY future's own
    token, or None if this particular tick didn't return usable data (same
    empty-token quirk _fetch_ltp_batch guards against)."""
    data = stoxkart_client.post("/quotes/ltp", {"exchange": "NFO", "tokens": [token]}) or []
    entry = next((item for item in data if item.get("token") == token), None)
    if entry is None:
        return None
    return float(entry["last_trade_price"]), float(entry.get("volume", 0))


def _refresh_once() -> None:
    if not stoxkart_client.is_authenticated():
        return

    option_meta = stoxkart_instruments.nearest_expiry_nifty_options(min_days_to_expiry=CREDIT_MIN_DAYS_TO_EXPIRY)
    _cache["credit_option_meta"] = option_meta

    if option_meta["keys"]:
        tokens = [option_meta["strikes_by_key"][k]["token"] for k in option_meta["keys"]]
        _cache["credit_option_quotes"] = _fetch_ltp_batch(tokens)
    else:
        _cache["credit_option_quotes"] = {}

    future = stoxkart_instruments.current_nifty_future()
    if future:
        tick = _fetch_future_tick(future["token"])
        if tick is not None:
            last_price, cum_volume = tick
            _cache["future_last_price"] = last_price
            stoxkart_candles.update(CREDIT_BIAS_TIMEFRAME, last_price, cum_volume)
            stoxkart_candles.update(CREDIT_ENTRY_TIMEFRAME, last_price, cum_volume)


async def refresh_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_refresh_once)
        except Exception:
            logger.exception("stoxkart market data refresh tick failed")
        await asyncio.sleep(MARKET_DATA_REFRESH_SECONDS)
