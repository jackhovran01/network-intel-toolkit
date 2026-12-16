"""Discovery layer: RSS/Atom, sitemap, list pages, and query feeds (methodology §4/§5).

Design points mirrored from the methodology:

* Encoding is forced from a per-site whitelist — never trust HTTP headers.
* ``event_date`` prefers the URL; the page meta/JSON-LD is the fallback.
* Rows outside the batch window are excluded and tallied in ``out_of_window``
  so a broken window is visible instead of silent (§4.2(7)).
* Per-source status uses the tri-state vocabulary: 0 network / 403 blocked /
  400 bad request — "finished with zero items" is never reported as success.
* A politeness delay is enforced per domain.
"""

from __future__ import annotations

import html as html_lib
import json as json_lib
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any, Callable

from ..security import parse_document_content, safe_urlopen
from .config import SourceConfig
from .window import BatchWindow

__all__ = [
    "Transport",
    "default_transport",
    "SourceResult",
    "collect_source",
    "preflight_source",
    "date_from_url",
    "parse_feed",
    "parse_sitemap",
]

Transport = Callable[[str], tuple[int, bytes, str]]  # (status, body, final_url)

MAX_BYTES = 5 * 1024 * 1024
DEFAULT_UA = "NetworkIntelToolkit-News/0.3 (+https://github.com/jackhovran01/network-intel-toolkit)"

# Standard feed locations probed by kind="auto" (never hardcode one path per site).
AUTO_FEED_PATHS = (
    "/feed/",
    "/rss",
    "/rss.xml",
    "/atom.xml",
    "/index.php?feed=rss2",
    "/?feed=rss2",
    "/feeds/posts/default",
    "/feed/rss/",
)

_ASSET_EXT = re.compile(
    r"\.(?:css|js|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|pdf|zip|mp4|mp3)(?:$|\?)", re.I
)
_NOISE_PATH = re.compile(r"/(?:tag|tags|category|author|page|search|login|about|contact|cart)/", re.I)

# URL-embedded dates: /2026/11/23/ · /2026-11-23 · _20261123 · 2026_11_23
_URL_DATE_RES = (
    re.compile(r"(?<!\d)((?:19|20)\d{2})[/-](\d{2})[/-](\d{2})(?!\d)"),
    re.compile(r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})(?!\d)"),
    re.compile(r"(?<!\d)((?:19|20)\d{2})_(\d{2})_(\d{2})(?!\d)"),
)

_META_DATE_KEYS = (
    "article:published_time",
    "og:article:published_time",
    "pubdate",
    "publishdate",
    "date",
    "dc.date",
    "dc.date.issued",
    "sailthru.date",
    "parsely-pub-date",
    "cXenseParse:publishtime",
)

_ISO_RE = re.compile(r"^((?:19|20)\d{2})-(\d{2})-(\d{2})")
_JSONLD_DATE_RE = re.compile(r'"date(?:Published|Modified)"\s*:\s*"([^"]{4,40})"')
_TIME_TAG_RE = re.compile(r"<time[^>]*\bdatetime\s*=\s*[\"']([^\"']+)[\"']", re.I)

_EN_DATE_FORMATS = ("%d %B %Y", "%B %d, %Y", "%d %b %Y", "%b %d, %Y")


def _valid_date(y: str, m: str, d: str) -> str | None:
    try:
        return datetime(int(y), int(m), int(d)).date().isoformat()
    except ValueError:
        return None


def date_from_url(url: str) -> str | None:
    """Extract a full YYYY-MM-DD date embedded in the URL (§4.2(2))."""
    for rx in _URL_DATE_RES:
        m = rx.search(url)
        if m:
            iso = _valid_date(m.group(1), m.group(2), m.group(3))
            if iso:
                return iso
    return None


def parse_day_string(raw: str) -> str | None:
    """Parse a feed/meta date string into YYYY-MM-DD or None."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)  # RFC 822 (pubDate)
        if dt is not None:
            return dt.date().isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    iso = _ISO_RE.match(raw)
    if iso:
        return _valid_date(iso.group(1), iso.group(2), iso.group(3))
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    for fmt in _EN_DATE_FORMATS:  # "18 November 2026" / "November 16, 2026" (§4.2(3))
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_feed(body: bytes, encoding: str | None = None) -> list[dict[str, str]]:
    """Parse RSS 2.0 / Atom / RDF feeds into {title, link, date, summary} dicts."""
    text = _decode(body, encoding)
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    items: list[dict[str, str]] = []
    for node in root.iter():
        if _local(node.tag) not in {"item", "entry"}:
            continue
        rec: dict[str, str] = {"title": "", "link": "", "date": "", "summary": ""}
        for child in node:
            name = _local(child.tag)
            if name == "title":
                rec["title"] = "".join(child.itertext()).strip()
            elif name == "link":
                href = child.attrib.get("href") or ""
                rel = (child.attrib.get("rel") or "alternate").lower()
                if href and rel == "alternate":
                    rec["link"] = href.strip()
                elif not rec["link"] and (child.text or "").strip():
                    rec["link"] = (child.text or "").strip()
                elif href and not rec["link"]:
                    rec["link"] = href.strip()
            elif name in {"pubdate", "published", "updated", "date", "dc:date"}:
                if not rec["date"]:
                    rec["date"] = "".join(child.itertext()).strip()
            elif name in {"description", "summary", "content", "content:encoded"}:
                if not rec["summary"]:
                    rec["summary"] = "".join(child.itertext()).strip()
        if rec["title"] and rec["link"]:
            items.append(rec)
    return items


def parse_sitemap(body: bytes, encoding: str | None = None) -> tuple[list[str], bool]:
    """Parse a sitemap (urlset) or sitemap index. Returns (urls, is_index)."""
    text = _decode(body, encoding)
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return [], False
    tag = _local(root.tag)
    urls: list[str] = []
    if tag == "sitemapindex":
        for loc in root.iter():
            if _local(loc.tag) == "loc" and (loc.text or "").strip():
                urls.append(loc.text.strip())
        return urls, True
    for node in root.iter():
        if _local(node.tag) == "url":
            for child in node:
                if _local(child.tag) == "loc" and (child.text or "").strip():
                    urls.append(child.text.strip())
                    break
    return urls, False


def _decode(body: bytes, encoding: str | None) -> str:
    """Decode with the per-site whitelist encoding; never sniff (§4.2(1))."""
    for enc in (encoding, "utf-8", "gb18030"):
        if not enc:
            continue
        try:
            return body.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return body.decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- HTTP


def default_transport(timeout: float = 15.0, user_agent: str = DEFAULT_UA) -> Transport:
    def _get(url: str) -> tuple[int, bytes, str]:
        req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "*/*"})
        try:
            with safe_urlopen(req, timeout=timeout, resolve_dns=True, respect_robots=False, user_agent=user_agent) as resp:
                return int(getattr(resp, "status", 200) or 200), resp.read(MAX_BYTES), resp.geturl()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(MAX_BYTES)
            except Exception:
                body = b""
            return int(exc.code), body, url
        except Exception:
            return 0, b"", url

    return _get


class _RateLimiter:
    def __init__(self) -> None:
        self._last: dict[str, float] = {}

    def wait(self, host: str, delay: float) -> None:
        if delay <= 0:
            return
        now = time.monotonic()
        prev = self._last.get(host)
        if prev is not None and now - prev < delay:
            time.sleep(delay - (now - prev))
        self._last[host] = time.monotonic()


_RATE = _RateLimiter()


# --------------------------------------------------------------------------- HTML helpers


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []
        self._href: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            href = dict(attrs).get("href")
            if href:
                self._href = href

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href:
            self.links.append(self._href)
            self._href = None


def extract_links(page_html: str, base_url: str) -> list[str]:
    parser = _AnchorParser()
    try:
        parser.feed(page_html)
    except Exception:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for href in parser.links:
        abs_url = urllib.parse.urljoin(base_url, href.split("#")[0])
        if not abs_url.startswith(("http://", "https://")) or abs_url in seen:
            continue
        seen.add(abs_url)
        out.append(abs_url)
    return out


def extract_meta_date(page_html: str) -> str | None:
    """Date from meta tags, JSON-LD datePublished, or <time datetime> (§4.2(3))."""
    doc = parse_document_content(page_html)
    for key in _META_DATE_KEYS:
        iso = parse_day_string(doc.meta.get(key, ""))
        if iso:
            return iso
    m = _JSONLD_DATE_RE.search(page_html[:200000])
    if m:
        iso = parse_day_string(m.group(1))
        if iso:
            return iso
    m = _TIME_TAG_RE.search(page_html[:200000])
    if m:
        iso = parse_day_string(m.group(1))
        if iso:
            return iso
    return None


def extract_body(page_html: str, min_chars: int = 100) -> str:
    """Extract article paragraphs. Returns '' when too short — never filler (不变量二)."""
    doc = parse_document_content(page_html)
    paras = [s["text"] for s in doc.segments if s.get("kind") == "p" and len(s.get("text", "")) >= 40]
    body = "\n".join(paras).strip()
    if len(re.sub(r"\s+", "", body)) < min_chars:
        return ""
    return body[:20000]


# --------------------------------------------------------------------------- collection


@dataclass
class SourceResult:
    site: str
    status: int  # 0 network | 403 blocked | 400 bad request | 200 ok
    note: str = ""
    rows: list[dict[str, Any]] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    discovered_feed: str | None = None  # for kind="auto" write-back suggestions

    @property
    def ok(self) -> bool:
        return self.status == 200 and bool(self.rows)


def _status_from_http(code: int) -> tuple[int, str]:
    if code in (401, 403, 407, 429, 451):
        return 403, f"http_{code}_blocked"
    if code in (400, 404, 410, 501):
        return 400, f"http_{code}"
    if code == 0:
        return 0, "network_error"
    if code >= 500:
        return 0, f"http_{code}"
    return 200, "ok"


def _build_row(
    *,
    cfg: SourceConfig,
    title: str,
    url: str,
    event_date: str | None,
    date_source: str,
    body: str,
    summary: str,
) -> dict[str, Any]:
    title = html_lib.unescape(re.sub(r"<[^>]+>", "", title or "")).strip()
    return {
        "title": title,
        "url": url,
        "event_date": event_date or "",
        "date_source": date_source,
        "date_precision": "d" if event_date else "",
        "body": body or "",
        "summary": html_lib.unescape(re.sub(r"<[^>]+>", " ", summary or "")).strip(),
        "source": cfg.name,
        "grade": cfg.grade,
        "prior": cfg.prior,
        "region_src": cfg.region,
        "out_of_window": "",
        "warnings": "",
    }


def _window_date(cfg: SourceConfig, url: str, transport: Transport, stats: dict[str, int]) -> tuple[str | None, str, str]:
    """Resolve event_date: URL first (免一次正文请求), then page meta."""
    if cfg.date_from in {"url", "meta"}:
        iso = date_from_url(url)
        if iso:
            return iso, "url", ""
        stats["date_missing_url"] = stats.get("date_missing_url", 0) + 1
    if cfg.date_from == "meta":
        host = urllib.parse.urlsplit(url).netloc
        _RATE.wait(host, cfg.delay)
        code, body, _ = transport(url)
        st, note = _status_from_http(code)
        if st != 200:
            return None, "meta", f"meta_fetch_{note}"
        page = _decode(body, cfg.encoding)
        iso = extract_meta_date(page)
        if iso:
            return iso, "meta", ""
        return None, "meta", "meta_date_missing"
    return None, "feed", "no_date_in_url"


def _finalize_rows(
    cfg: SourceConfig,
    raw_rows: list[dict[str, Any]],
    window: BatchWindow,
    transport: Transport,
) -> SourceResult:
    stats = {"picked": len(raw_rows), "in_window": 0, "out_of_window": 0, "date_missing": 0, "short_title": 0}
    rows: list[dict[str, Any]] = []
    for raw in raw_rows:
        title = raw.get("title", "").strip()
        if len(title) < 6:
            stats["short_title"] += 1
            continue
        event_date = raw.get("event_date") or ""
        date_source = raw.get("date_source", "feed")
        warnings = raw.get("warnings", "")
        url = raw["url"]
        if not event_date:
            if cfg.date_from == "url" or cfg.kind in {"list", "sitemap", "auto"}:
                event_date, date_source, note = _window_date(cfg, url, transport, stats)
                if note:
                    warnings = f"{warnings};{note}" if warnings else note
        if not event_date:
            stats["date_missing"] += 1
            continue  # 不变量一: never fall back to the retrieval date
        body = raw.get("body", "")
        if cfg.fetch_body and not body and cfg.date_from == "meta":
            host = urllib.parse.urlsplit(url).netloc
            _RATE.wait(host, cfg.delay)
            code, page_bytes, _ = transport(url)
            st, note = _status_from_http(code)
            if st == 200:
                body = extract_body(_decode(page_bytes, cfg.encoding))
            else:
                warnings = f"{warnings};body_fetch_{note}" if warnings else f"body_fetch_{note}"
        if not window.contains(event_date):
            stats["out_of_window"] += 1
            continue  # excluded from candidates; counted so a broken window shows up
        stats["in_window"] += 1
        rows.append(
            _build_row(
                cfg=cfg,
                title=title,
                url=url,
                event_date=event_date,
                date_source=date_source,
                body=body,
                summary=raw.get("summary", ""),
            )
        )
        rows[-1]["out_of_window"] = ""
        rows[-1]["warnings"] = warnings
    return SourceResult(site=cfg.name, status=200, note="ok", rows=rows, stats=stats)


def _feed_rows(cfg: SourceConfig, url_template: str, queries: list[str], transport: Transport) -> tuple[list[dict], int, str]:
    raw_rows: list[dict] = []
    q_list = queries or [""]
    worst_status, worst_note = 200, "ok"
    for q in q_list:
        url = url_template.replace("{query}", urllib.parse.quote(q)) if "{query}" in url_template else url_template
        host = urllib.parse.urlsplit(url).netloc
        _RATE.wait(host, cfg.delay)
        code, body, final_url = transport(url)
        st, note = _status_from_http(code)
        if st != 200:
            worst_status, worst_note = st, note
            if st in (403, 400, 0):
                continue
        items = parse_feed(body, cfg.encoding)
        if not items and st == 200:
            worst_status, worst_note = 200, "empty_feed"
        for it in items:
            raw_rows.append(
                {
                    "title": it["title"],
                    "url": it["link"],
                    "event_date": parse_day_string(it.get("date", "")) or "",
                    "date_source": "feed",
                    "summary": it.get("summary", ""),
                    "body": "",
                }
            )
        if len(raw_rows) >= cfg.max_items * max(1, len(q_list)):
            break
    return raw_rows[: cfg.max_items * max(1, len(q_list))], worst_status, worst_note


def _list_rows(cfg: SourceConfig, transport: Transport, base_url: str, page_html: str) -> list[dict]:
    links = extract_links(page_html, base_url)
    pat = cfg.pattern
    picked: list[str] = []
    for link in links:
        path = urllib.parse.urlsplit(link).path
        if _ASSET_EXT.search(link) or _NOISE_PATH.search(path):
            continue
        if pat:
            if not pat.search(link):
                continue
        else:
            # heuristic: article-ish links only (date in path preferred)
            if len(path) < 12 or path in {"", "/"}:
                continue
        if link not in picked:
            picked.append(link)
        if len(picked) >= cfg.max_items:
            break
    rows = []
    for link in picked:
        iso = date_from_url(link)
        rows.append(
            {
                "title": "",  # title comes from meta fetch below
                "url": link,
                "event_date": iso or "",
                "date_source": "url" if iso else "",
                "summary": "",
                "body": "",
            }
        )
    return rows


def _enrich_list_titles(cfg: SourceConfig, rows: list[dict], transport: Transport) -> None:
    """For list pages: fetch the article for title (+ date/body when needed)."""
    for row in rows:
        if row.get("title"):
            continue
        host = urllib.parse.urlsplit(row["url"]).netloc
        _RATE.wait(host, cfg.delay)
        code, body, _ = transport(row["url"])
        st, note = _status_from_http(code)
        if st != 200:
            row["warnings"] = f"article_fetch_{note}"
            continue
        page = _decode(body, cfg.encoding)
        doc = parse_document_content(page)
        og = doc.meta.get("og:title", "")
        row["title"] = (og or doc.title or "").strip()
        if not row.get("event_date"):
            iso = extract_meta_date(page)
            if iso:
                row["event_date"] = iso
                row["date_source"] = "meta"
        if cfg.fetch_body:
            row["body"] = extract_body(page)


def collect_source(cfg: SourceConfig, window: BatchWindow, transport: Transport | None = None) -> SourceResult:
    """Run one configured source against ``window`` and return its candidate rows."""
    get = transport or default_transport()
    stats: dict[str, int] = {}
    try:
        if cfg.kind in {"rss", "query"}:
            raw_rows, status, note = _feed_rows(cfg, cfg.url, cfg.queries, get)
            res = _finalize_rows(cfg, raw_rows, window, get)
            res.status, res.note = status, note if status != 200 else res.note
            if status != 200:
                res.rows = []
            res.stats.update(stats)
            return res

        if cfg.kind == "sitemap":
            host = urllib.parse.urlsplit(cfg.url).netloc
            _RATE.wait(host, cfg.delay)
            code, body, _ = get(cfg.url)
            st, note = _status_from_http(code)
            if st != 200:
                return SourceResult(cfg.name, st, note)
            urls, is_index = parse_sitemap(body, cfg.encoding)
            if is_index:
                urls = urls[:3]
                more: list[str] = []
                for sm in urls:
                    _RATE.wait(urllib.parse.urlsplit(sm).netloc, cfg.delay)
                    c2, b2, _ = get(sm)
                    if _status_from_http(c2)[0] == 200:
                        more.extend(parse_sitemap(b2, cfg.encoding)[0])
                urls = more
            picked = [u for u in urls if (cfg.pattern is None or cfg.pattern.search(u))][: cfg.max_items]
            raw_rows = [
                {"title": "", "url": u, "event_date": date_from_url(u) or "", "date_source": "url" if date_from_url(u) else "", "summary": "", "body": ""}
                for u in picked
            ]
            _enrich_list_titles(cfg, raw_rows, get)
            res = _finalize_rows(cfg, raw_rows, window, get)
            res.stats.update({"picked": len(raw_rows)})
            return res

        # list / auto -------------------------------------------------------
        host = urllib.parse.urlsplit(cfg.url).netloc
        _RATE.wait(host, cfg.delay)
        code, body, final_url = get(cfg.url)
        st, note = _status_from_http(code)
        if st != 200:
            return SourceResult(cfg.name, st, note)
        page = _decode(body, cfg.encoding)
        discovered: str | None = None

        if cfg.kind == "auto":
            # probe standard feed paths before falling back to list extraction
            for path in AUTO_FEED_PATHS:
                feed_url = urllib.parse.urljoin(final_url, path)
                _RATE.wait(host, cfg.delay)
                fcode, fbody, _ = get(feed_url)
                if _status_from_http(fcode)[0] != 200:
                    continue
                items = parse_feed(fbody, cfg.encoding)
                if items:
                    discovered = feed_url
                    raw_rows = [
                        {
                            "title": it["title"],
                            "url": it["link"],
                            "event_date": parse_day_string(it.get("date", "")) or "",
                            "date_source": "feed",
                            "summary": it.get("summary", ""),
                            "body": "",
                        }
                        for it in items
                    ]
                    res = _finalize_rows(cfg, raw_rows, window, get)
                    res.discovered_feed = discovered
                    res.note = f"auto:feed:{path}"
                    return res

        raw_rows = _list_rows(cfg, get, final_url, page)
        _enrich_list_titles(cfg, raw_rows, get)
        res = _finalize_rows(cfg, raw_rows, window, get)
        res.note = "auto:list_fallback" if cfg.kind == "auto" else "list"
        return res
    except Exception as exc:  # noqa: BLE001 - one source must never kill the batch
        return SourceResult(cfg.name, 0, f"exception:{type(exc).__name__}:{exc}")


def preflight_source(cfg: SourceConfig, transport: Transport | None = None) -> dict[str, Any]:
    """Probe a source and judge usability on items + field completeness (§5.2).

    Verdicts: OK (usable) / DEGRADED (partial: low date coverage, few items) /
    DEAD (blocked, unreachable, or empty).
    """
    from datetime import timedelta

    # widen the probe window to the last 60 days so feeds listing recent-but-not-today
    # items still surface (preflight judges *usability*, not this batch's window)
    today = datetime.now().date()
    wide = BatchWindow(
        date=today.isoformat(),
        batch="2300",
        window_from=(today - timedelta(days=60)).isoformat(),
        window_to=today.isoformat(),
    )
    res = collect_source(cfg, wide, transport)
    items = res.stats.get("picked", 0) or len(res.rows)
    in_window = res.stats.get("in_window", 0)
    date_missing = res.stats.get("date_missing", 0)
    denom = items or 0
    date_rate = 1.0 if denom == 0 else round((denom - date_missing) / denom, 3)
    if res.status in (0, 400, 403) or items == 0:
        verdict = "DEAD" if res.status != 200 else "DEAD"
        if res.status == 200 and items == 0:
            verdict = "DEAD"
    elif date_rate < 0.5 or in_window < 3:
        verdict = "DEGRADED"
    else:
        verdict = "OK"
    return {
        "site": cfg.name,
        "region": cfg.region,
        "kind": cfg.kind,
        "status": res.status,
        "note": res.note,
        "items": items,
        "in_window": in_window,
        "date_parse_rate": date_rate,
        "discovered_feed": res.discovered_feed,
        "verdict": verdict,
    }
