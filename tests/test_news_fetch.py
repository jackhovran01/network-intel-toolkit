"""Discovery layer tests: dates, feeds, sitemaps, collection, preflight (§4/§5)."""

from datetime import date

from network_intel_toolkit.news.config import SourceConfig, load_words, default_config_dir
from network_intel_toolkit.news.fetch import (
    collect_source,
    date_from_url,
    extract_body,
    extract_meta_date,
    parse_day_string,
    parse_feed,
    parse_sitemap,
    preflight_source,
)
from network_intel_toolkit.news.window import compute_window

WINDOW = compute_window(date(2026, 12, 16), "2300")  # 2026-12-11 .. 2026-12-16


def _transport(mapping: dict[str, tuple[int, bytes]] | None = None, default: tuple[int, bytes] = (404, b"")):
    mapping = mapping or {}
    def get(url: str) -> tuple[int, bytes, str]:
        for key, val in mapping.items():
            if key in url:
                return val[0], val[1], url
        return default[0], default[1], url

    return get


# ---------------------------------------------------------------- dates


def test_date_from_url_patterns():
    assert date_from_url("https://x.com/2026/11/23/some-story") == "2026-11-23"
    assert date_from_url("https://x.com/news/2026-11-23/story") == "2026-11-23"
    assert date_from_url("https://x.com/a/20261123/story") == "2026-11-23"
    assert date_from_url("https://x.com/Training_202611/") is None  # year-month only
    assert date_from_url("https://x.com/no-date/story") is None


def test_parse_day_string_english_formats():
    # §4.2(3): both British and American spellings must parse
    assert parse_day_string("18 November 2026") == "2026-11-18"
    assert parse_day_string("November 16, 2026") == "2026-11-16"
    assert parse_day_string("Wed, 16 Dec 2026 08:00:00 +0000") == "2026-12-16"
    assert parse_day_string("2026-12-15T10:00:00Z") == "2026-12-15"
    assert parse_day_string("") is None
    assert parse_day_string("not a date") is None


def test_extract_meta_date():
    html = '<html><head><meta property="article:published_time" content="2026-12-14T06:00:00Z"></head></html>'
    assert extract_meta_date(html) == "2026-12-14"
    html2 = '<script type="application/ld+json">{"datePublished": "2026-12-13"}</script>'
    assert extract_meta_date(html2) == "2026-12-13"
    html3 = '<time datetime="2026-12-12">Dec 12</time>'
    assert extract_meta_date(html3) == "2026-12-12"


def test_extract_body_never_returns_boilerplate():
    nav = "<html>" + "".join(f"<p>导航链接{i}号栏目入口</p>" for i in range(10)) + "</html>"
    assert extract_body(nav) == ""  # too short/substantive-less → empty (不变量二)
    article = "<html>" + "".join(
        f"<p>这是一段足够长的正文内容，详细讲述了产业动态、扩产计划与产能爬坡的细节信息，编号{i}。</p>"
        for i in range(6)
    ) + "</html>"
    body = extract_body(article)
    assert len(body) > 100


# ---------------------------------------------------------------- feeds


RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>Test Feed</title>
<item><title>Example company expands silicon capacitor capacity</title>
  <link>https://example.com/2026/12/14/story-a</link>
  <pubDate>Tue, 15 Dec 2026 08:00:00 +0000</pubDate>
  <description>Summary of the story long enough to be useful for downstream readers everywhere.</description></item>
<item><title>Short</title><link>https://example.com/x</link></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom Feed</title>
<entry><title>Co-packaged optics demo announced by lab</title>
  <link rel="alternate" href="https://example.com/entry-1"/>
  <published>2026-12-15</published>
  <summary>A CPO demonstration result.</summary></entry>
</feed>"""


def test_parse_feed_rss_and_atom():
    items = parse_feed(RSS)
    assert len(items) == 2
    assert items[0]["title"].startswith("Example company")
    assert items[0]["link"].endswith("story-a")
    assert parse_day_string(items[0]["date"]) == "2026-12-15"
    entries = parse_feed(ATOM)
    assert len(entries) == 1
    assert entries[0]["link"] == "https://example.com/entry-1"
    assert entries[0]["date"] == "2026-12-15"


def test_parse_sitemap_urlset_and_index():
    urlset = b"""<?xml version="1.0"?><urlset>
<url><loc>https://x.com/2026/12/14/a</loc></url>
<url><loc>https://x.com/2026/12/15/b</loc></url></urlset>"""
    urls, is_index = parse_sitemap(urlset)
    assert not is_index and len(urls) == 2
    idx = b"""<?xml version="1.0"?><sitemapindex>
<sitemap><loc>https://x.com/sitemap-1.xml</loc></sitemap></sitemapindex>"""
    urls, is_index = parse_sitemap(idx)
    assert is_index and urls == ["https://x.com/sitemap-1.xml"]


# ---------------------------------------------------------------- collection


def test_collect_rss_enforces_window_and_date_rules():
    cfg = SourceConfig(name="demo", url="https://feed.example/rss", kind="rss", date_from="feed", delay=0)
    feed = b"""<?xml version="1.0"?><rss><channel>
<item><title>Story inside window about silicon photonics</title><link>https://a.com/1</link><pubDate>Tue, 15 Dec 2026 08:00:00 +0000</pubDate></item>
<item><title>Old story from october silicon photonics</title><link>https://a.com/2</link><pubDate>Thu, 01 Oct 2026 08:00:00 +0000</pubDate></item>
<item><title>No date story about silicon photonics</title><link>https://a.com/3</link></item>
<item><title>Tiny</title><link>https://a.com/4</link><pubDate>Tue, 15 Dec 2026 08:00:00 +0000</pubDate></item>
</channel></rss>"""
    res = collect_source(cfg, WINDOW, _transport({"feed.example": (200, feed)}))
    assert res.status == 200
    # in-window kept, out-of-window excluded and counted, dateless dropped, short title dropped
    assert len(res.rows) == 1
    assert res.stats["out_of_window"] == 1
    assert res.stats["date_missing"] == 1
    assert res.stats["short_title"] == 1
    assert res.rows[0]["event_date"] == "2026-12-15"


def test_collect_maps_http_status_to_tristate():
    cfg = SourceConfig(name="blocked", url="https://blocked.example/rss", kind="rss", delay=0)
    res = collect_source(cfg, WINDOW, _transport({"blocked.example": (403, b"denied")}))
    assert res.status == 403
    res2 = collect_source(cfg, WINDOW, _transport(default=(0, b"")))
    assert res2.status == 0
    res3 = collect_source(cfg, WINDOW, _transport({"blocked.example": (404, b"")}))
    assert res3.status == 400  # wrong request / gone → distinguishable from network failure


def test_collect_list_page_with_url_dates():
    cfg = SourceConfig(
        name="listsite",
        url="https://list.example/news",
        kind="list",
        url_pattern=r"/20\d{2}/\d{2}/\d{2}/",
        date_from="url",
        delay=0,
        fetch_body=False,
    )
    page = b"""<html><body>
<a href="https://list.example/2026/12/15/inside-window-story">Inside</a>
<a href="https://list.example/2026/10/01/old-story">Old</a>
<a href="https://list.example/style.css">css</a>
<a href="https://list.example/tag/news/">tag</a>
</body></html>"""
    titles = {
        "list.example/2026/12/15": "<html><head><title>Inside window headline story</title></head><body><p>正文</p></body></html>".encode(),
        "list.example/2026/10/01": b"<html><head><title>Old headline story here</title></head></html>",
    }
    mapping = {"list.example/news": (200, page)}
    mapping.update({k: (200, v) for k, v in titles.items()})
    res = collect_source(cfg, WINDOW, _transport(mapping))
    assert res.status == 200
    assert len(res.rows) == 1
    assert res.rows[0]["event_date"] == "2026-12-15"
    assert res.rows[0]["title"] == "Inside window headline story"


def test_collect_auto_probes_feed_before_list():
    cfg = SourceConfig(name="autosite", url="https://auto.example/", kind="auto", date_from="feed", delay=0)
    feed = b"""<?xml version="1.0"?><rss><channel>
<item><title>Autodiscovered feed story headline</title><link>https://auto.example/a</link><pubDate>Tue, 15 Dec 2026 08:00:00 +0000</pubDate></item>
</channel></rss>"""
    home = b"<html><body><a href='/nope'>x</a></body></html>"

    def get(url: str):
        if "/feed/" in url:
            return 200, feed, url
        return 200, home, url

    res = collect_source(cfg, WINDOW, get)
    assert res.status == 200
    assert res.discovered_feed == "https://auto.example/feed/"
    assert len(res.rows) == 1


def test_query_source_expands_template():
    cfg = SourceConfig(
        name="gn",
        url="https://news.example/rss/search?q={query}",
        kind="query",
        queries=["silicon photonics"],
        date_from="feed",
        delay=0,
    )
    feed = b"""<?xml version="1.0"?><rss><channel>
<item><title>Query result headline about photonics</title><link>https://news.example/r/1</link><pubDate>Tue, 15 Dec 2026 08:00:00 +0000</pubDate></item>
</channel></rss>"""
    seen: list[str] = []

    def get(url: str):
        seen.append(url)
        return 200, feed, url

    res = collect_source(cfg, WINDOW, get)
    assert "silicon%20photonics" in seen[0]
    assert len(res.rows) == 1


def test_exception_in_one_source_does_not_kill_batch():
    cfg = SourceConfig(name="boom", url="https://boom.example/", kind="list", delay=0)

    def get(url: str):
        raise RuntimeError("boom")

    res = collect_source(cfg, WINDOW, get)
    assert res.status == 0
    assert "exception" in res.note


def test_preflight_verdicts():
    words = load_words(default_config_dir() / "words.toml")
    ok_cfg = SourceConfig(name="ok", url="https://ok.example/rss", kind="rss", date_from="feed", delay=0)
    feed = b"""<?xml version="1.0"?><rss><channel>""" + b"".join(
        f"<item><title>Story {i} about silicon photonics advances</title><link>https://ok.example/{i}</link><pubDate>Tue, 15 Dec 2026 08:00:00 +0000</pubDate></item>".encode()
        for i in range(5)
    ) + b"""</channel></rss>"""
    out = preflight_source(ok_cfg, _transport({"ok.example": (200, feed)}))
    assert out["verdict"] == "OK"
    assert out["items"] == 5
    assert out["date_parse_rate"] == 1.0

    dead_cfg = SourceConfig(name="dead", url="https://dead.example/rss", kind="rss", delay=0)
    out2 = preflight_source(dead_cfg, _transport(default=(403, b"")))
    assert out2["verdict"] == "DEAD"
    assert out2["status"] == 403
