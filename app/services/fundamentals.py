"""Fundamental data (P/E, P/B, market cap, volume) for the value-swing
watchlist signal - Kite Connect has no fundamentals at all, and NSE's own
quote-equity API (which has this data) is blocked by a much stronger
bot-protection layer than the corporate-announcements endpoint news_feed.py
already scrapes successfully - confirmed by direct testing, not assumed.

Yahoo Finance's unofficial quote API is used instead: a single batched call
covers all of NIFTY 50 at once (no per-symbol N+1 fetching), and reliably
returns trailingPE/priceToBook/marketCap/volume for NSE-listed symbols under
the ".NS" suffix. This is the same undocumented endpoint the popular
`yfinance` library wraps - it requires a short-lived "crumb" token from a
cookie-authenticated session, and Yahoo has a documented history of changing
this mechanism without notice (see yfinance's own issue tracker). Every
call site here degrades gracefully on failure (logs and returns empty/None)
rather than raising - a broken fundamentals fetch should never take down the
rest of the watchlist, same principle as every other external-data
integration in this app.
"""
import logging
import time

import requests

from app.index_constituents import NIFTY500_SYMBOLS

logger = logging.getLogger(__name__)

# Yahoo's batched quote endpoint comfortably handles more than this in one
# call, but chunking keeps each individual request URL a sane length and
# limits the blast radius of one failed request to a fraction of the
# universe rather than all 500 symbols at once.
YAHOO_BATCH_SIZE = 50

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
}

FUNDAMENTALS_CACHE_TTL_SECONDS = 6 * 60 * 60  # fundamentals move quarterly at most - no need to refetch often
_cache: dict = {"fundamentals": {}, "fetched_at": None}

_crumb_cache: dict = {"crumb": None, "session": None}


def _get_crumb_session() -> tuple[requests.Session, str] | None:
    session = requests.Session()
    session.headers.update(_HEADERS)
    try:
        session.get("https://fc.yahoo.com", timeout=10)
        crumb = session.get("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=10).text.strip()
        if not crumb:
            return None
        return session, crumb
    except Exception:
        logger.warning("fundamentals: Yahoo crumb handshake failed", exc_info=True)
        return None


def fetch_yahoo_quotes(symbols: list[str]) -> dict[str, dict]:
    """Batched Yahoo Finance quote calls (YAHOO_BATCH_SIZE symbols per
    request) covering every symbol given - returns {symbol: raw_quote_dict},
    keyed by the plain NSE symbol (the ".NS" is stripped back off). Symbols
    Yahoo doesn't return anything for are simply absent from the result, not
    an error; one failed batch just means that batch's symbols are missing,
    not the whole call failing."""
    handshake = _get_crumb_session()
    if handshake is None:
        return {}
    session, crumb = handshake

    combined: dict[str, dict] = {}
    for i in range(0, len(symbols), YAHOO_BATCH_SIZE):
        batch = symbols[i:i + YAHOO_BATCH_SIZE]
        yahoo_symbols = [f"{s}.NS" for s in batch]
        try:
            resp = session.get(
                "https://query1.finance.yahoo.com/v7/finance/quote",
                params={"symbols": ",".join(yahoo_symbols), "crumb": crumb},
                timeout=15,
            )
            resp.raise_for_status()
            results = resp.json()["quoteResponse"]["result"]
        except Exception:
            logger.warning("fundamentals: Yahoo quote batch fetch failed", exc_info=True)
            continue

        combined.update({
            item["symbol"][:-3]: item for item in results if item.get("symbol", "").endswith(".NS")
        })

    return combined


def parse_fundamentals(raw_quote: dict) -> dict:
    """{'pe','pb','market_cap','volume','avg_volume_3m'} - any field Yahoo
    didn't return for this symbol comes back as None rather than being
    omitted, so callers can rely on the key always being present."""
    return {
        "pe": raw_quote.get("trailingPE"),
        "pb": raw_quote.get("priceToBook"),
        "market_cap": raw_quote.get("marketCap"),
        "volume": raw_quote.get("regularMarketVolume"),
        "avg_volume_3m": raw_quote.get("averageDailyVolume3Month"),
    }


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, int(len(sorted_values) * pct / 100))
    return sorted_values[idx]


def screen_by_fundamentals(
    fundamentals_by_symbol: dict[str, dict], pe_percentile: float = 50, pb_percentile: float = 50,
) -> set[str]:
    """Symbols whose P/E AND P/B both sit at or below the given percentile
    of the batch (default: the median) - "cheap relative to its NIFTY 50
    peers right now", not a fixed hardcoded threshold that would need
    per-sector tuning we have no reliable source for. Symbols missing
    either figure are excluded rather than assumed to pass."""
    valid = {s: f for s, f in fundamentals_by_symbol.items() if f.get("pe") and f.get("pb")}
    if not valid:
        return set()

    pe_cutoff = _percentile(sorted(f["pe"] for f in valid.values()), pe_percentile)
    pb_cutoff = _percentile(sorted(f["pb"] for f in valid.values()), pb_percentile)
    return {s for s, f in valid.items() if f["pe"] <= pe_cutoff and f["pb"] <= pb_cutoff}


def get_cached_fundamentals(symbols: list[str] = NIFTY500_SYMBOLS) -> dict[str, dict]:
    """{symbol: {'pe','pb','market_cap','volume','avg_volume_3m'}}, cached
    for FUNDAMENTALS_CACHE_TTL_SECONDS. Returns whatever was last
    successfully fetched (possibly empty) if a refresh fails - never raises."""
    cached_at = _cache["fetched_at"]
    if cached_at and time.time() - cached_at < FUNDAMENTALS_CACHE_TTL_SECONDS:
        return _cache["fundamentals"]

    raw = fetch_yahoo_quotes(symbols)
    if not raw:
        return _cache["fundamentals"]  # keep serving the last good snapshot rather than going blank on a transient failure

    _cache["fundamentals"] = {symbol: parse_fundamentals(quote) for symbol, quote in raw.items()}
    _cache["fetched_at"] = time.time()
    return _cache["fundamentals"]
