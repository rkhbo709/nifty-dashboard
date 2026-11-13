"""Aggregates the Nifty 50 Overview tab's payload from the already-warm
market_data cache plus a couple of small extra Kite calls (prior-day NIFTY
OHLC for pivot points, cached per day). Pure math lives in
market_overview_calc.py; this module is the Kite/Firestore-touching glue.

Deliberately omits FII/DII net flows - that data isn't available through
Kite Connect at all (it comes from NSE's own end-of-day bhavcopy files, not
any broker API), so rather than fabricate a number, the tile doesn't exist.
Sensex and Gold/Crude tiles depend on the account having BSE/MCX segments
active - they read as None (frontend shows "unavailable") if those quotes
don't resolve, rather than silently omitting the field.
"""
import datetime
import logging

from app import ist_time
from app.config import NIFTY50_SYMBOLS, NIFTY50_WEIGHTS, NIFTY_INDEX_KEY
from app.index_constituents import SECTOR_SYMBOLS
from app.services import breadth_calc, instruments, market_data, market_overview_calc, options_selector, pcr_calc, premium_exit
from app.services.market_data import BANKNIFTY_KEY, MCX_COMMODITY_NAMES, SENSEX_KEY, VIX_KEY

logger = logging.getLogger(__name__)

_prior_day_cache: dict = {"date": None, "high": None, "low": None}


def _previous_trading_day(day: datetime.date) -> datetime.date:
    prev = day - datetime.timedelta(days=1)
    while prev.weekday() >= 5:  # skip weekends; a holiday just comes back with <2 candles
        prev -= datetime.timedelta(days=1)
    return prev


def _nifty_prior_day_high_low(kite) -> tuple[float | None, float | None]:
    today = ist_time.now_ist().date()
    if _prior_day_cache["date"] == today:
        return _prior_day_cache["high"], _prior_day_cache["low"]

    token = instruments.nifty_index_instrument_token(kite)
    if not token:
        return None, None

    prev_day = _previous_trading_day(today)
    candles = premium_exit.fetch_day_candles(kite, token, prev_day, "day")
    high = max((c["high"] for c in candles), default=None)
    low = min((c["low"] for c in candles), default=None)
    _prior_day_cache.update({"date": today, "high": high, "low": low})
    return high, low


def _quote_tile(quote: dict | None) -> dict | None:
    """{"last_price","change","change_pct"} from a plain live quote, or None
    if that quote never resolved (segment not active, or not yet fetched)."""
    if not quote:
        return None
    last_price = quote["last_price"]
    prev_close = quote["ohlc"]["close"]
    change = last_price - prev_close
    return {
        "last_price": last_price,
        "change": change,
        "change_pct": (change / prev_close * 100) if prev_close else None,
    }


def build_overview(kite) -> dict:
    cache = market_data.get_cache()
    equity_quotes = cache["equity_quotes"]

    index_quote = equity_quotes.get(NIFTY_INDEX_KEY)
    spot = None
    nifty_tile = None
    if index_quote:
        spot = index_quote["last_price"]
        prev_close = index_quote["ohlc"]["close"]
        day_high = index_quote["ohlc"].get("high")
        day_low = index_quote["ohlc"].get("low")
        nifty_tile = {
            "last_price": spot,
            "change": spot - prev_close,
            "change_pct": ((spot - prev_close) / prev_close * 100) if prev_close else None,
            "day_high": day_high,
            "day_low": day_low,
            "day_range": (day_high - day_low) if (day_high is not None and day_low is not None) else None,
        }

    # Sentiment split: % of NIFTY 50 constituents advancing vs declining
    # right now - a real, already-computed breadth read, not a fabricated
    # "sentiment score".
    price_pairs = {
        symbol: (q["last_price"], q["ohlc"]["close"])
        for symbol in NIFTY50_SYMBOLS
        if (q := equity_quotes.get(f"NSE:{symbol}"))
    }
    breadth = breadth_calc.compute(price_pairs, weights=NIFTY50_WEIGHTS, index_level=spot)
    sentiment = None
    if breadth["total"]:
        sentiment = {
            "bullish_pct": breadth["advances"] / breadth["total"] * 100,
            "bearish_pct": breadth["declines"] / breadth["total"] * 100,
            "advances": breadth["advances"],
            "declines": breadth["declines"],
        }

    sensex_tile = _quote_tile(equity_quotes.get(SENSEX_KEY))
    banknifty_tile = _quote_tile(equity_quotes.get(BANKNIFTY_KEY))

    fear_greed = None
    vix_quote = equity_quotes.get(VIX_KEY)
    if vix_quote:
        fear_greed = market_overview_calc.compute_fear_greed_score(vix_quote["last_price"])

    # Keyed by the clean commodity name ("GOLD"/"CRUDEOIL"), not the
    # resolved expiry-coded tradingsymbol (e.g. "GOLD26AUGFUT") - the
    # instrument-resolution cache (per-day, see instruments.current_mcx_future)
    # makes re-resolving here free, and it's what the frontend actually
    # looks up by.
    commodity_quotes = cache.get("commodity_quotes", {})
    commodities = {}
    for name in MCX_COMMODITY_NAMES:
        future = instruments.current_mcx_future(kite, name)
        quote = commodity_quotes.get(f"MCX:{future['tradingsymbol']}") if future else None
        commodities[name] = _quote_tile(quote)

    pivot_points = None
    cpr = None
    prior_day = None
    prior_high, prior_low = _nifty_prior_day_high_low(kite)
    if prior_high is not None and prior_low is not None and index_quote:
        prior_close = index_quote["ohlc"]["close"]
        pivot_points = market_overview_calc.compute_pivot_points(
            prev_high=prior_high, prev_low=prior_low, prev_close=prior_close,
        )
        cpr = market_overview_calc.compute_cpr(
            prev_high=prior_high, prev_low=prior_low, prev_close=prior_close,
        )
        prior_day = {"high": prior_high, "low": prior_low, "close": prior_close}

    option_chain = None
    option_meta = cache.get("option_meta", {})
    option_quotes = cache.get("option_quotes", {})

    # Always fetch fresh option data on-demand (don't rely on stale cache)
    try:
        market_data.refresh_option_data_once(kite)
        option_meta = cache.get("option_meta", {})
        option_quotes = cache.get("option_quotes", {})
        logger.info(f"Fetched option data: {len(option_quotes)} quotes, expiry={option_meta.get('expiry')}")
    except Exception as e:
        logger.error(f"Failed to fetch option data: {e}")

    if option_meta.get("strikes_by_key") and spot is not None:
        T = options_selector._years_to_expiry(option_meta["expiry"]) if option_meta.get("expiry") else None
        rows = pcr_calc.compute_oi_by_strike(option_quotes, option_meta, spot=spot, num_strikes=15, T=T)
        max_pain = market_overview_calc.compute_max_pain(rows)
        pcr = pcr_calc.compute(option_quotes, option_meta)

        atm_row = min(rows, key=lambda r: abs(r["strike"] - spot)) if rows else None
        top_oi_strikes = sorted(rows, key=lambda r: r.get("call_oi", 0) + r.get("put_oi", 0), reverse=True)[:3]

        option_chain = {
            "expiry": option_meta.get("expiry"),
            "atm_strike": atm_row["strike"] if atm_row else None,
            "atm": atm_row,
            "max_pain": max_pain,
            "pcr": pcr["pcr"],
            "top_oi_strikes": top_oi_strikes,
        }

    wide_quotes = cache.get("wide_equity_quotes", {})
    sectors = []
    for name, symbols in SECTOR_SYMBOLS.items():
        sector_pairs = {
            symbol: (q["last_price"], q["ohlc"]["close"])
            for symbol in symbols
            if (q := wide_quotes.get(f"NSE:{symbol}"))
        }
        if not sector_pairs:
            continue
        avg_pct_change = sum(
            (cur - ref) / ref * 100 for cur, ref in sector_pairs.values() if ref
        ) / len(sector_pairs)
        sectors.append({"sector": name, "avg_pct_change": avg_pct_change})
    sectors.sort(key=lambda s: s["avg_pct_change"], reverse=True)

    trend = None
    if spot is not None and pivot_points is not None:
        trend = "Uptrend" if spot > pivot_points["pivot"] else "Downtrend"

    return {
        "nifty": nifty_tile,
        "sentiment": sentiment,
        "sensex": sensex_tile,
        "banknifty": banknifty_tile,
        "fear_greed": fear_greed,
        "commodities": commodities,
        "pivot_points": pivot_points,
        "cpr": cpr,
        "prior_day": prior_day,
        "option_chain": option_chain,
        "sectors": sectors,
        "trend": trend,
        "updated_at": cache["updated_at"],
    }
