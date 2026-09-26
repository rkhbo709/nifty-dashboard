from app.services import news_feed

# --- parse_rss_items ---

_SAMPLE_RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel>
<item>
  <title>Nifty ends flat, banking stocks drag</title>
  <link>https://example.com/story1</link>
  <pubDate>Thu, 09 Jul 2026 10:30:00 GMT</pubDate>
</item>
<item>
  <title>Gold prices rise on weak dollar</title>
  <link>https://example.com/story2</link>
  <pubDate>Thu, 09 Jul 2026 09:00:00 GMT</pubDate>
</item>
</channel></rss>"""


def test_parse_rss_items_extracts_title_link_source_and_date():
    items = news_feed.parse_rss_items(_SAMPLE_RSS, "Economic Times")
    assert len(items) == 2
    assert items[0]["title"] == "Nifty ends flat, banking stocks drag"
    assert items[0]["link"] == "https://example.com/story1"
    assert items[0]["source"] == "Economic Times"
    assert items[0]["category"] == "news"
    assert items[0]["published_at"] == "2026-07-09T10:30:00+00:00"


def test_parse_rss_items_skips_item_missing_title_or_link():
    xml = """<rss><channel>
    <item><title>Has both</title><link>https://example.com/a</link></item>
    <item><title>No link here</title></item>
    <item><link>https://example.com/b</link></item>
    </channel></rss>"""
    items = news_feed.parse_rss_items(xml, "Test")
    assert len(items) == 1
    assert items[0]["title"] == "Has both"


def test_parse_rss_items_tolerates_missing_or_unparseable_pubdate():
    xml = """<rss><channel>
    <item><title>No date</title><link>https://example.com/a</link></item>
    <item><title>Bad date</title><link>https://example.com/b</link><pubDate>not-a-date</pubDate></item>
    </channel></rss>"""
    items = news_feed.parse_rss_items(xml, "Test")
    assert items[0]["published_at"] is None
    assert items[1]["published_at"] is None


# --- parse_nse_announcements ---

def test_parse_nse_announcements_filters_to_nifty50_only():
    raw = [
        {"symbol": "RELIANCE", "sm_name": "Reliance Industries", "desc": "Board Meeting",
         "an_dt": "09-Jul-2026 17:32:00", "attchmntFile": "https://nse.example/a.pdf"},
        {"symbol": "SOMERANDOMCO", "sm_name": "Some Random Co", "desc": "Board Meeting",
         "an_dt": "09-Jul-2026 17:00:00"},
    ]
    items = news_feed.parse_nse_announcements(raw)
    assert len(items) == 1
    assert items[0]["source"] == "NSE"
    assert items[0]["category"] == "announcement"
    assert items[0]["title"] == "Reliance Industries: Board Meeting"
    assert items[0]["link"] == "https://nse.example/a.pdf"
    assert items[0]["published_at"] == "2026-07-09T17:32:00"


def test_parse_nse_announcements_skips_row_with_empty_title():
    raw = [{"symbol": "RELIANCE", "sm_name": "", "desc": ""}]
    items = news_feed.parse_nse_announcements(raw)
    assert items == []


def test_parse_nse_announcements_tolerates_bad_date():
    raw = [{"symbol": "RELIANCE", "sm_name": "Reliance Industries", "desc": "Board Meeting",
            "an_dt": "garbage"}]
    items = news_feed.parse_nse_announcements(raw)
    assert items[0]["published_at"] is None


# --- merge_and_sort ---

def test_merge_and_sort_orders_newest_first():
    a = [{"title": "Older", "published_at": "2026-07-09T09:00:00", "source": "A", "category": "news", "link": "x"}]
    b = [{"title": "Newer", "published_at": "2026-07-09T10:00:00", "source": "B", "category": "news", "link": "y"}]
    result = news_feed.merge_and_sort(a, b)
    assert [i["title"] for i in result] == ["Newer", "Older"]


def test_merge_and_sort_drops_duplicate_titles_across_sources():
    a = [{"title": "Same story", "published_at": "2026-07-09T09:00:00", "source": "A", "category": "news", "link": "x"}]
    b = [{"title": "Same story", "published_at": "2026-07-09T09:05:00", "source": "B", "category": "news", "link": "y"}]
    result = news_feed.merge_and_sort(a, b)
    assert len(result) == 1


def test_merge_and_sort_items_without_timestamp_sort_last():
    dated = [{"title": "Has date", "published_at": "2026-07-09T09:00:00", "source": "A", "category": "news", "link": "x"}]
    undated = [{"title": "No date", "published_at": None, "source": "B", "category": "news", "link": "y"}]
    result = news_feed.merge_and_sort(undated, dated)
    assert [i["title"] for i in result] == ["Has date", "No date"]
