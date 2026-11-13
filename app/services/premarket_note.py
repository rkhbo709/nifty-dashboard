"""AI-synthesized daily "premarket plan" - built once a day, well before the
09:15 open, from real overnight/pre-open data: GIFT NIFTY, US market closes,
the prior session's pivot/CPR levels, PCR/OI/max-pain, breadth, and the
latest news headlines.

GIFT NIFTY and the US indices (Dow/S&P/Nasdaq) are NOT available through Kite
Connect at all - neither is an NSE/BSE/MCX instrument, so there's no
kite.quote() call that can ever resolve them. Both are scraped from public
pages instead (fetch_gift_nifty/fetch_us_markets below) - same "unofficial,
can silently break if the source changes its markup" caveat already
documented for news_feed.py's NSE-announcements scraper, and same "degrade to
None/unavailable, never fabricate a number" posture as market_overview.py's
Sensex/Gold/Crude tiles. Each source fails independently - one broken scrape
never blocks the note from generating with whatever else resolved.

Auto-generates once per day at PREMARKET_NOTE_GENERATE_TIME, cached for the
rest of the day (the in-memory _cache, same single-instance assumption as
market_regime_ai's own cache) - a manual /api/premarket-note/regenerate call
forces a fresh one at any time. Purely informational: never gates or changes
any real strategy's behavior.
"""
import asyncio
import json
import logging
import re

import requests

from app import ist_time, kite_client, state_store
from app.config import (
    ANTHROPIC_API_KEY,
    PREMARKET_NOTE_GENERATE_TIME,
    PREMARKET_NOTE_LOOP_SECONDS,
    PREMARKET_NOTE_MODEL,
    PREMARKET_NOTE_NEWS_ITEMS,
)
from app.services import market_overview, news_feed

logger = logging.getLogger(__name__)

_cache: dict = {
    "date": None, "bias": None, "confidence": None, "plan": None,
    "risks": None, "inputs": None, "generated_at": None,
}

_SCRAPE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
}

# giftnifty.org is a small third-party site with no official API - this
# regex targets its current markup (a "font-number" price span followed by a
# "percent" div with a positive/negative class). If the site redesigns this
# markup, this just stops matching and fetch_gift_nifty() returns None (logged
# as a warning) rather than raising - the rest of the note still generates.
_GIFT_NIFTY_URL = "https://giftnifty.org/"
_GIFT_NIFTY_PRICE_RE = re.compile(r'class="font-number">([\d,]+)<small>(\.\d+)</small>')
_GIFT_NIFTY_CHANGE_RE = re.compile(
    r'class="percent"><div class="(positive|negative)">.*?>([+-][\d.]+)%.*?>([+-][\d.]+)<', re.DOTALL,
)

# Yahoo Finance's public (unofficial, undocumented) chart endpoint - no API
# key, widely used for exactly this kind of read-only index snapshot. Index
# tickers, not any Kite/NSE instrument.
_YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
_US_INDEX_SYMBOLS = {"Dow Jones": "%5EDJI", "S&P 500": "%5EGSPC", "Nasdaq": "%5EIXIC"}


def get_cached_note() -> dict:
    return _cache


def fetch_gift_nifty() -> dict | None:
    try:
        resp = requests.get(_GIFT_NIFTY_URL, headers=_SCRAPE_HEADERS, timeout=8)
        resp.raise_for_status()
        html = resp.text
        price_match = _GIFT_NIFTY_PRICE_RE.search(html)
        if not price_match:
            return None
        last_price = float(price_match.group(1).replace(",", "") + price_match.group(2))
        change_match = _GIFT_NIFTY_CHANGE_RE.search(html)
        change_pct = float(change_match.group(2)) if change_match else None
        change = float(change_match.group(3)) if change_match else None
        if change_match and change_match.group(1) == "negative":
            change_pct, change = -abs(change_pct), -abs(change)
        return {"last_price": last_price, "change": change, "change_pct": change_pct}
    except Exception as e:
        logger.warning("premarket_note: GIFT NIFTY fetch failed: %s", e)
        return None


def fetch_us_markets() -> dict:
    results = {}
    for name, symbol in _US_INDEX_SYMBOLS.items():
        try:
            resp = requests.get(_YAHOO_CHART_URL.format(symbol=symbol), headers=_SCRAPE_HEADERS, timeout=8)
            resp.raise_for_status()
            meta = resp.json()["chart"]["result"][0]["meta"]
            last_price = meta["regularMarketPrice"]
            prev_close = meta.get("previousClose") or meta.get("chartPreviousClose")
            change = (last_price - prev_close) if prev_close else None
            change_pct = (change / prev_close * 100) if (change is not None and prev_close) else None
            results[name] = {"last_price": last_price, "change": change, "change_pct": change_pct}
        except Exception as e:
            logger.warning("premarket_note: US market fetch failed for %s: %s", name, e)
            results[name] = None
    return results


def _build_inputs() -> dict:
    gift_nifty = fetch_gift_nifty()
    us_markets = fetch_us_markets()
    news_items = news_feed.get_cache()["items"][:PREMARKET_NOTE_NEWS_ITEMS]

    key_levels = None
    prior_day = None
    option_chain = None
    sentiment = None
    nifty_spot = None
    if kite_client.is_authenticated():
        try:
            overview = market_overview.build_overview(kite_client.get_kite())
            key_levels = {"pivot_points": overview["pivot_points"], "cpr": overview["cpr"]}
            prior_day = overview["prior_day"]
            option_chain = overview["option_chain"]
            sentiment = overview["sentiment"]
            nifty_spot = overview.get("nifty_tile", {}).get("last_price")
        except Exception:
            logger.exception("premarket_note: market_overview fetch failed")

    return {
        "gift_nifty": gift_nifty,
        "us_markets": us_markets,
        "prior_day": prior_day,
        "key_levels": key_levels,
        "option_chain": option_chain,
        "sentiment": sentiment,
        "nifty_spot": nifty_spot,
        "news": [{"title": n["title"], "source": n["source"]} for n in news_items],
    }


_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "bias": {"type": "string", "enum": ["bullish", "bearish", "neutral"]},
        "confidence": {"type": "integer"},
        "plan": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                "MAX 4 short numbered pointers (e.g. '1. ...'), each under 15 words - a phrase, "
                "not a sentence or paragraph. No sub-clauses joined with commas/semicolons. Where a "
                "pointer references a level, use the EXACT real number from the data given (never "
                "round into a vague range like '24150-24200') - the real pivot/CPR/OI numbers are "
                "shown separately on the page too, so being precise here keeps this pointer and that "
                "number consistent."
            ),
        },
        "risks": {
            "type": "array",
            "items": {"type": "string"},
            "description": "MAX 3 short risks, each under 12 words.",
        },
    },
    "required": ["bias", "confidence", "plan", "risks"],
    "additionalProperties": False,
}


def _build_prompt(inputs: dict) -> str:
    return (
        "You are helping prepare a premarket trading plan for NIFTY 50 (Indian stock market, "
        "opens 09:15 IST) options/futures intraday trading. Here is today's real premarket data:\n\n"
        f"GIFT NIFTY (overnight futures indicator): {json.dumps(inputs['gift_nifty'])}\n"
        f"US markets last close: {json.dumps(inputs['us_markets'])}\n"
        f"Prior day NIFTY high/low/close: {json.dumps(inputs['prior_day'])}\n"
        f"Key levels (pivot points + CPR from prior session): {json.dumps(inputs['key_levels'])}\n"
        f"Option chain snapshot (PCR/max pain/top OI strikes): {json.dumps(inputs['option_chain'])}\n"
        f"Breadth/sentiment (advances vs declines): {json.dumps(inputs['sentiment'])}\n"
        f"Recent news headlines: {json.dumps(inputs['news'])}\n\n"
        "Based on this, give an overall bullish/bearish/neutral bias with a confidence 0-100. "
        "The exact pivot/CPR/OI numbers above are already shown to the trader directly elsewhere on "
        "the page (don't repeat them all here) - your job is a short numbered day plan (max 4 "
        "pointers, each a short phrase under 15 words, not a sentence) that INTERPRETS those levels "
        "(which ones matter most today and why, in a few words), plus a short list of risks (max 3, "
        "under 12 words each). No filler, no restating the data verbatim, no vague rounded ranges - "
        "if you reference a level, use its exact real number. If a data point above is null/"
        "unavailable, just work with what's there rather than guessing a number for it."
    )


def _classify(inputs: dict) -> dict | None:
    import anthropic

    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        response = client.messages.create(
            model=PREMARKET_NOTE_MODEL,
            max_tokens=2000,
            output_config={"format": {"type": "json_schema", "schema": _PLAN_SCHEMA}},
            messages=[{"role": "user", "content": _build_prompt(inputs)}],
        )
        if response.stop_reason == "refusal":
            logger.warning("premarket_note: plan request refused")
            return None
        text = next(b.text for b in response.content if b.type == "text")
        return json.loads(text)
    except Exception:
        logger.exception("premarket_note: plan generation failed")
        return None


def _generate(today: str) -> dict:
    inputs = _build_inputs()
    result = _classify(inputs)
    if result is None:
        return _cache  # leave the cache as-is (yesterday's note, or None) - next tick retries

    _cache.update({
        "date": today,
        "bias": result["bias"],
        "confidence": result["confidence"],
        "plan": result["plan"],
        "risks": result["risks"],
        "inputs": inputs,
        "generated_at": ist_time.now_ist().isoformat(),
    })
    state_store.log_premarket_note(dict(_cache))
    return _cache


def force_regenerate() -> dict:
    """Called from POST /api/premarket-note/regenerate - always produces a
    fresh note regardless of PREMARKET_NOTE_GENERATE_TIME or whether one was
    already generated today."""
    return _generate(ist_time.now_ist().date().isoformat())


def _tick() -> None:
    if not ANTHROPIC_API_KEY:
        return
    today = ist_time.now_ist().date().isoformat()
    if _cache["date"] == today:
        return  # already generated today
    if not ist_time.is_past_ist_time(PREMARKET_NOTE_GENERATE_TIME):
        return
    _generate(today)


async def refresh_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("premarket_note tick failed")
        await asyncio.sleep(PREMARKET_NOTE_LOOP_SECONDS)
