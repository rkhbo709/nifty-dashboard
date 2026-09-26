"""Background refresh loop + in-memory cache for a merged news feed: general
market/business RSS headlines plus NSE corporate announcements filtered to
NIFTY 50 constituents.

Deliberately independent of Kite auth - this is public data from RSS feeds
and NSE's own site, not the broker API, so it works even before today's Kite
login. Each source is fetched defensively: a single feed timing out or NSE's
anti-bot page blocking the request only drops that source for this cycle,
never the whole feed (see build_news_feed).

NSE's corporate-announcements endpoint is not a documented/stable public
API - it's the same JSON endpoint nseindia.com's own website calls, gated
behind a cookie handshake that mimics a browser visit. It can start
returning 401/403 at any time if NSE changes its anti-bot rules; when that
happens this module just logs a warning and the feed falls back to RSS-only
rather than crashing.
"""
import asyncio
import datetime
import email.utils
import logging
import xml.etree.ElementTree as ET

import requests

from app.config import NEWS_MAX_ITEMS, NEWS_REFRESH_SECONDS, NEWS_RSS_FEEDS, NIFTY50_SYMBOLS

logger = logging.getLogger(__name__)

_cache: dict = {"items": [], "updated_at": None}

_NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}


def get_cache() -> dict:
    return _cache


def parse_rss_items(xml_text: str, source_name: str) -> list[dict]:
    """Parse an RSS 2.0 <channel><item> feed into the app's common shape.
    Skips any item missing a title or link rather than raising - feed
    quality varies and one malformed item shouldn't drop the rest."""
    items = []
    root = ET.fromstring(xml_text)
    for item in root.iter("item"):
        title_el = item.find("title")
        link_el = item.find("link")
        if title_el is None or link_el is None or not (title_el.text and link_el.text):
            continue
        pub_date_el = item.find("pubDate")
        published_at = None
        if pub_date_el is not None and pub_date_el.text:
            try:
                published_at = email.utils.parsedate_to_datetime(pub_date_el.text).isoformat()
            except (TypeError, ValueError):
                published_at = None
        items.append({
            "title": title_el.text.strip(),
            "link": link_el.text.strip(),
            "source": source_name,
            "category": "news",
            "published_at": published_at,
        })
    return items


def parse_nse_announcements(raw: list[dict]) -> list[dict]:
    """NSE's corporate-announcements JSON rows -> the app's common shape,
    filtered to NIFTY 50 constituents only (NSE's feed covers every listed
    company; unfiltered it would drown out everything else)."""
    nifty50 = set(NIFTY50_SYMBOLS)
    items = []
    for row in raw:
        symbol = row.get("symbol")
        if symbol not in nifty50:
            continue
        desc = row.get("desc") or row.get("attchmntText") or ""
        if not desc:
            continue
        company = row.get("sm_name") or symbol
        title = f"{company}: {desc}".strip(": ")
        published_at = None
        an_dt = row.get("an_dt")
        if an_dt:
            try:
                published_at = datetime.datetime.strptime(an_dt, "%d-%b-%Y %H:%M:%S").isoformat()
            except ValueError:
                published_at = None
        items.append({
            "title": title,
            "link": row.get("attchmntFile") or "https://www.nseindia.com/companies-listing/corporate-filings-announcements",
            "source": "NSE",
            "category": "announcement",
            "published_at": published_at,
        })
    return items


def fetch_rss_headlines() -> list[dict]:
    items = []
    for source_name, url in NEWS_RSS_FEEDS:
        try:
            resp = requests.get(url, headers=_NSE_HEADERS, timeout=8)
            resp.raise_for_status()
            items.extend(parse_rss_items(resp.text, source_name))
        except Exception as e:
            logger.warning("news_feed: RSS fetch failed for %s: %s", source_name, e)
    return items


def fetch_nse_announcements() -> list[dict]:
    try:
        session = requests.Session()
        session.headers.update(_NSE_HEADERS)
        session.get("https://www.nseindia.com/", timeout=8)
        resp = session.get(
            "https://www.nseindia.com/api/corporate-announcements?index=equities", timeout=8,
        )
        resp.raise_for_status()
        return parse_nse_announcements(resp.json())
    except Exception as e:
        logger.warning("news_feed: NSE announcements fetch failed: %s", e)
        return []


def merge_and_sort(*item_lists: list[dict]) -> list[dict]:
    """Combine sources, drop exact-title duplicates (RSS feeds often
    re-syndicate the same wire story), sort newest-first. Items with no
    parseable timestamp sort last rather than being dropped."""
    seen_titles = set()
    combined = []
    for items in item_lists:
        for item in items:
            if item["title"] in seen_titles:
                continue
            seen_titles.add(item["title"])
            combined.append(item)
    combined.sort(key=lambda i: i["published_at"] or "", reverse=True)
    return combined[:NEWS_MAX_ITEMS]


def build_news_feed() -> list[dict]:
    return merge_and_sort(fetch_rss_headlines(), fetch_nse_announcements())


async def refresh_loop() -> None:
    while True:
        try:
            items = await asyncio.to_thread(build_news_feed)
            _cache["items"] = items
            _cache["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        except Exception:
            logger.exception("news_feed: refresh cycle failed")
        await asyncio.sleep(NEWS_REFRESH_SECONDS)
