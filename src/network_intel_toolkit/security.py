"""Security, URL validation, robots.txt, HTML parsing, and source-family clustering."""

from __future__ import annotations

import ipaddress
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from .models import new_id, sha256_text

TRACKING_QUERY_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ref",
        "spm",
        "from",
        "t",
        "scm",
        "vt",
        "_hsenc",
        "mkt_tok",
        "igshid",
    }
)

REPOST_ATTRIBUTION_RE = re.compile(
    r"(?:来源|转载自|转自|原载于|文源)\s*[:：]\s*([^\s|｜,，。;；]{2,20})"
)

BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
BLOCKED_HOSTNAMES = frozenset({"localhost", "metadata.google.internal", "metadata"})

STRONG_PAYWALL_OR_CAPTCHA_PATTERNS = (
    re.compile(r"\b(cf-challenge|verify you are human|unusual traffic)\b", re.I),
    re.compile(r"\b(subscribe to continue reading|sign in to read|log in to view)\b", re.I),
    re.compile(r"(登录后查看|付费阅读|订阅后继续阅读|人机验证)"),
)

SHORT_PAGE_PAYWALL_PATTERNS = (
    re.compile(r"\b(captcha|paywall)\b", re.I),
    re.compile(r"(请登录|访问受限)"),
)

PROMPT_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.I),
    re.compile(r"system\s+prompt", re.I),
    re.compile(r"export\s+all\s+secrets", re.I),
    re.compile(r"(忽略之前|无视以上)(所有)?指令"),
)

_ROBOTS_CACHE_LOCK = threading.Lock()
_ROBOTS_CACHE: dict[tuple[str, str], tuple[float, urllib.robotparser.RobotFileParser | None, str]] = {}
_ROBOTS_CACHE_TTL_SEC = 600.0
_ROBOTS_CACHE_MAX_SIZE = 256


class UnsafeURLError(ValueError):
    """Raised when a URL violates public-fetch SSRF or scheme policies."""


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_url(url: str, *, resolve_dns: bool = False) -> str:
    """Validate that ``url`` is an http/https URL not targeting private/internal hosts."""
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        raise UnsafeURLError(f"Disallowed URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise UnsafeURLError("Credentials in URLs are disallowed.")
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise UnsafeURLError("URL must contain a valid hostname.")
    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(BLOCKED_HOST_SUFFIXES):
        raise UnsafeURLError(f"Blocked internal/reserved hostname: {hostname}")

    # Direct IP literal check (do NOT catch UnsafeURLError inside ValueError handler!)
    parsed_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        parsed_ip = ipaddress.ip_address(hostname)
    except ValueError:
        parsed_ip = None
    if parsed_ip is not None and _is_forbidden_ip(parsed_ip):
        raise UnsafeURLError(f"Blocked non-public IP address: {hostname}")

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        except socket.gaierror as exc:
            raise UnsafeURLError(f"DNS resolution failed for {hostname}: {exc}") from exc
        for info in infos:
            addr = info[4][0]
            try:
                ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if _is_forbidden_ip(ip):
                raise UnsafeURLError(f"Host {hostname} resolved to blocked IP {addr}")

    return url.strip()


def canonicalize_url(url: str) -> str:
    """Normalize a URL for deduplication by removing tracking params and fragments."""
    parsed = urllib.parse.urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    if (scheme == "http" and netloc.endswith(":80")) or (scheme == "https" and netloc.endswith(":443")):
        netloc = netloc.rsplit(":", 1)[0]
    path = re.sub(r"/+", "/", parsed.path or "/")
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    query_pairs = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_QUERY_PARAMS
    ]
    query_pairs.sort()
    query = urllib.parse.urlencode(query_pairs)
    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def extract_domain(url: str) -> str:
    """Return normalized lowercase domain from URL."""
    return (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")


def compute_text_shingles(text: str, k: int = 5) -> set[str]:
    """Generate normalized character k-shingles suitable for both Chinese and English."""
    cleaned = re.sub(r"[\s\W_]+", "", text.lower(), flags=re.UNICODE)
    if not cleaned:
        return set()
    if len(cleaned) <= k:
        return {cleaned}
    return {cleaned[i : i + k] for i in range(len(cleaned) - k + 1)}


def jaccard_similarity(a: set[str], b: set[str]) -> float:
    """Compute Jaccard similarity between two sets."""
    if not a or not b:
        return 0.0
    union_len = len(a | b)
    return len(a & b) / union_len if union_len else 0.0


def _strip_boilerplate_for_shingles(text: str) -> str:
    """Drop short navigation/footer-style lines before computing similarity shingles."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) <= 2:
        return text or ""
    substantive = [ln for ln in lines if len(ln) >= 20]
    if substantive:
        return "\n".join(substantive)
    return text or ""


def extract_repost_attribution(text: str) -> str | None:
    """Extract an upstream wire/source name from common Chinese repost lines (e.g. '来源：C114')."""
    if not text:
        return None
    m = REPOST_ATTRIBUTION_RE.search(text[:1200])
    if not m:
        return None
    val = m.group(1).strip().lower()
    return val if val else None


def find_evidence_snippet(
    *,
    title: str = "",
    content: str = "",
    needle: str,
    context_chars: int = 80,
) -> dict[str, Any] | None:
    """Locate ``needle`` across both ``title`` and ``content`` (case-insensitive fallback).

    Returns ``{"locator", "field", "excerpt", "start", "end"}`` or ``None``.
    """
    if not needle:
        return None
    for field_name, hay in (("content", content or ""), ("title", title or "")):
        if not hay:
            continue
        idx = hay.find(needle)
        if idx < 0:
            idx = hay.lower().find(needle.lower())
        if idx >= 0:
            lo = max(0, idx - context_chars)
            hi = min(len(hay), idx + len(needle) + context_chars * 2)
            return {
                "field": field_name,
                "locator": f"{field_name}:char:{lo}-{hi}",
                "excerpt": hay[lo:hi].strip(),
                "start": idx,
                "end": idx + len(needle),
            }
    return None


def assign_source_family_id(
    *,
    url: str,
    title: str,
    text: str,
    publisher: str | None,
    existing_sources: list[dict[str, Any]],
    explicit_family_hint: str | None = None,
    similarity_threshold: float = 0.60,
) -> tuple[str, str]:
    """Cluster syndicated/mirrored sources into a shared ``source_family_id``.

    Returns ``(source_family_id, reason)``.
    """
    if explicit_family_hint:
        return explicit_family_hint, "explicit_family_hint"

    canon_url = canonicalize_url(url)
    norm_title = re.sub(r"[\s\W_]+", "", (title or "").lower(), flags=re.UNICODE)
    cleaned_body = _strip_boilerplate_for_shingles(text or "")
    shingles = compute_text_shingles(cleaned_body or title or "")
    content_hash = sha256_text(re.sub(r"\s+", " ", (text or "").strip()))
    repost_src = extract_repost_attribution(text or "")

    for src in existing_sources:
        fam_id = src.get("source_family_id")
        if not fam_id:
            continue
        other_url = src.get("url") or ""
        if other_url and canonicalize_url(other_url) == canon_url:
            return fam_id, "canonical_url_match"
        other_text = src.get("text_content") or ""
        other_hash = sha256_text(re.sub(r"\s+", " ", other_text.strip())) if other_text else ""
        if content_hash and other_hash and content_hash == other_hash and len(text.strip()) > 30:
            return fam_id, "exact_normalized_content_match"
        other_title = re.sub(r"[\s\W_]+", "", (src.get("title") or "").lower(), flags=re.UNICODE)
        if norm_title and other_title and len(norm_title) >= 8 and norm_title == other_title:
            if not other_text or not text:
                return fam_id, "exact_title_match"
        if repost_src and other_text:
            other_repost = extract_repost_attribution(other_text)
            other_pub = (src.get("publisher") or extract_domain(other_url)).strip().lower()
            if (other_repost and other_repost == repost_src) or (other_pub and repost_src in other_pub):
                if shingles:
                    sim_attr = jaccard_similarity(shingles, compute_text_shingles(_strip_boilerplate_for_shingles(other_text)))
                    if sim_attr >= 0.30:
                        return fam_id, f"repost_attribution_match:{repost_src}:{sim_attr:.2f}"
        if shingles and other_text:
            other_body = _strip_boilerplate_for_shingles(other_text)
            other_shingles = compute_text_shingles(other_body)
            sim = jaccard_similarity(shingles, other_shingles)
            if sim >= similarity_threshold:
                return fam_id, f"syndicated_content_similarity:{sim:.2f}"

    domain = extract_domain(url)
    base_seed = publisher.strip().lower() if publisher else (domain or canon_url)
    # Use content fingerprint when body is substantial so unrelated articles from the same
    # domain remain distinguishable while identical reposts collapse via checks above.
    # Publisher/domain independence is additionally checked during verification.
    if text and len(text.strip()) >= 40:
        return new_id("FAM", f"{base_seed}:{content_hash[:16]}"), "new_source_family"
    return new_id("FAM", f"{base_seed}:{canon_url}"), "new_source_family"


def detect_access_block_signals(status_code: int | None, body_text: str) -> tuple[bool, str | None]:
    """Detect HTTP access restrictions, paywalls, or CAPTCHAs."""
    if status_code in {401, 403, 407, 429, 451}:
        return True, f"http_{status_code}_restricted"
    raw = body_text or ""
    sample = raw[:4000]
    for pattern in STRONG_PAYWALL_OR_CAPTCHA_PATTERNS:
        m = pattern.search(sample)
        if m:
            return True, f"content_restriction_signal:{m.group(0)[:40]}"
    # Avoid false positives when normal nav/footer words like "请登录" appear on long public articles.
    plain_len = len(re.sub(r"<[^>]+>", " ", raw).strip())
    if plain_len < 600:
        for pattern in SHORT_PAGE_PAYWALL_PATTERNS:
            m = pattern.search(sample)
            if m:
                return True, f"content_restriction_signal:{m.group(0)[:40]}"
    return False, None


def detect_prompt_injection_signals(text: str) -> list[str]:
    """Flag potential prompt-injection strings in untrusted fetched content."""
    hits: list[str] = []
    for pattern in PROMPT_INJECTION_PATTERNS:
        match = pattern.search(text or "")
        if match:
            hits.append(match.group(0)[:60])
    return hits


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that re-validates SSRF rules and robots.txt on every hop."""

    def __init__(
        self,
        *,
        max_redirects: int = 5,
        resolve_dns: bool = True,
        respect_robots: bool = False,
        user_agent: str = "NetworkIntelToolkit",
        timeout: float = 5.0,
    ) -> None:
        super().__init__()
        self.max_redirects = max_redirects
        self.resolve_dns = resolve_dns
        self.respect_robots = respect_robots
        self.user_agent = user_agent
        self.timeout = timeout
        self._redirect_count = 0

    def redirect_request(self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> urllib.request.Request:
        self._redirect_count += 1
        if self._redirect_count > self.max_redirects:
            raise UnsafeURLError(f"Too many redirects (>{self.max_redirects})")
        target_url = urllib.parse.urljoin(req.full_url, newurl)
        validate_public_url(target_url, resolve_dns=self.resolve_dns)
        if self.respect_robots:
            allowed, note = check_robots_txt(target_url, user_agent=self.user_agent, timeout=self.timeout)
            if not allowed:
                raise UnsafeURLError(f"Redirect target blocked by robots.txt ({note}): {target_url}")

        new_req = super().redirect_request(req, fp, code, msg, headers, target_url)
        if new_req is None:
            raise UnsafeURLError(f"Redirect rejected: {target_url}")
        # Never forward Authorization/Cookie headers across origins.
        old_origin = urllib.parse.urlsplit(req.full_url)[:2]
        new_origin = urllib.parse.urlsplit(target_url)[:2]
        if old_origin != new_origin:
            for sensitive in ("Authorization", "Proxy-authorization", "Cookie"):
                new_req.remove_header(sensitive)
        return new_req


def safe_urlopen(
    req_or_url: str | urllib.request.Request,
    *,
    timeout: float = 15.0,
    max_redirects: int = 5,
    resolve_dns: bool = True,
    respect_robots: bool = False,
    user_agent: str = "NetworkIntelToolkit",
) -> Any:
    """Open an HTTP(S) request while enforcing SSRF checks on initial and redirected hops."""
    if isinstance(req_or_url, str):
        url = req_or_url
        req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    else:
        req = req_or_url
        url = req.full_url
    validate_public_url(url, resolve_dns=resolve_dns)
    opener = urllib.request.build_opener(
        _SafeRedirectHandler(
            max_redirects=max_redirects,
            resolve_dns=resolve_dns,
            respect_robots=respect_robots,
            user_agent=user_agent,
            timeout=min(timeout, 5.0),
        )
    )
    return opener.open(req, timeout=timeout)  # nosec B310


def clear_robots_cache() -> None:
    """Clear the in-memory robots.txt cache."""
    with _ROBOTS_CACHE_LOCK:
        _ROBOTS_CACHE.clear()


def check_robots_txt(
    url: str,
    *,
    user_agent: str = "NetworkIntelToolkit",
    timeout: float = 5.0,
    fail_open: bool = False,
) -> tuple[bool, str]:
    """Cached, redirect-safe robots.txt check. Returns ``(allowed, note)``.

    HTTP 404/410 means no robots.txt exists and crawling is permitted. Network errors,
    timeouts, or 5xx responses fail closed unless ``fail_open=True``.
    """
    parsed = urllib.parse.urlsplit(url)
    origin = (parsed.scheme.lower(), parsed.netloc.lower())
    robots_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "/robots.txt", "", ""))
    now = time.monotonic()

    with _ROBOTS_CACHE_LOCK:
        cached = _ROBOTS_CACHE.get(origin)
        if cached and now < cached[0]:
            rp, cached_note = cached[1], cached[2]
            if rp is None:
                if cached_note.startswith("robots_missing"):
                    return True, cached_note
                return (True, cached_note) if fail_open else (False, cached_note)
            allowed = rp.can_fetch(user_agent, url)
            delay = rp.crawl_delay(user_agent)
            note = "robots_allowed" if allowed else "robots_disallowed"
            if delay is not None:
                note = f"{note}:crawl_delay={delay}"
            return allowed, note

    rp_obj: urllib.robotparser.RobotFileParser | None = None
    cache_note = ""
    try:
        validate_public_url(robots_url, resolve_dns=True)
        req = urllib.request.Request(robots_url, headers={"User-Agent": user_agent})
        with safe_urlopen(req, timeout=timeout, max_redirects=3, resolve_dns=True, respect_robots=False, user_agent=user_agent) as resp:
            status = getattr(resp, "status", 200)
            if status in {404, 410}:
                cache_note = f"robots_missing_http_{status}"
            elif status >= 400:
                cache_note = f"robots_http_{status}"
            else:
                raw = resp.read(65536).decode("utf-8", errors="ignore")
                rp_obj = urllib.robotparser.RobotFileParser()
                rp_obj.parse(raw.splitlines())
                cache_note = "robots_parsed"
    except urllib.error.HTTPError as exc:
        if exc.code in {404, 410}:
            cache_note = f"robots_missing_http_{exc.code}"
        else:
            cache_note = f"robots_http_{exc.code}"
    except UnsafeURLError as exc:
        cache_note = f"robots_unsafe_redirect:{exc}"
    except Exception as exc:
        cache_note = f"robots_unavailable:{type(exc).__name__}"

    with _ROBOTS_CACHE_LOCK:
        if len(_ROBOTS_CACHE) >= _ROBOTS_CACHE_MAX_SIZE:
            _ROBOTS_CACHE.clear()
        _ROBOTS_CACHE[origin] = (now + _ROBOTS_CACHE_TTL_SEC, rp_obj, cache_note)

    if rp_obj is None:
        if cache_note.startswith("robots_missing"):
            return True, cache_note
        return (True, cache_note) if fail_open else (False, cache_note)

    allowed = rp_obj.can_fetch(user_agent, url)
    delay = rp_obj.crawl_delay(user_agent)
    note = "robots_allowed" if allowed else "robots_disallowed"
    if delay is not None:
        note = f"{note}:crawl_delay={delay}"
    return allowed, note


@dataclass
class ParsedDocument:
    title: str = ""
    meta: dict[str, str] = field(default_factory=dict)
    segments: list[dict[str, Any]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)
    plain_text: str = ""


class _SafeHTMLDocumentParser(HTMLParser):
    SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "iframe", "template"})
    BLOCK_TAGS = frozenset({"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "section", "article"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._current_tag: str | None = None
        self._buf: list[str] = []
        self.title_parts: list[str] = []
        self.meta: dict[str, str] = {}
        self.blocks: list[tuple[str, str]] = []
        # Table parsing state
        self._in_table = False
        self._table_idx = 0
        self._current_rows: list[list[str]] = []
        self._current_row: list[str] | None = None
        self._in_cell = False
        self._cell_buf: list[str] = []
        self.tables: list[dict[str, Any]] = []

    def _flush_block(self) -> None:
        if not self._buf:
            return
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf = []
        if text:
            self.blocks.append((self._current_tag or "p", text))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self._in_title = True
        elif t == "meta":
            key = attr_map.get("property") or attr_map.get("name") or ""
            val = attr_map.get("content") or ""
            if key and val:
                self.meta[key.lower()] = val.strip()
        elif t == "table":
            self._flush_block()
            self._in_table = True
            self._table_idx += 1
            self._current_rows = []
        elif t == "tr" and self._in_table:
            self._current_row = []
        elif t in {"td", "th"} and self._in_table and self._current_row is not None:
            self._in_cell = True
            self._cell_buf = []
        elif t in self.BLOCK_TAGS and not self._in_table:
            self._flush_block()
            self._current_tag = t
        elif t == "br":
            if self._in_cell:
                self._cell_buf.append(" ")
            elif not self._in_table:
                self._buf.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if t == "title":
            self._in_title = False
        elif t in {"td", "th"} and self._in_cell and self._current_row is not None:
            cell_text = re.sub(r"\s+", " ", "".join(self._cell_buf)).strip()
            self._current_row.append(cell_text)
            self._in_cell = False
            self._cell_buf = []
        elif t == "tr" and self._in_table and self._current_row is not None:
            if any(cell for cell in self._current_row):
                self._current_rows.append(self._current_row)
            self._current_row = None
        elif t == "table" and self._in_table:
            self._in_table = False
            if self._current_rows:
                self.tables.append({"table_id": f"table:{self._table_idx}", "rows": self._current_rows})
            self._current_rows = []
        elif t in self.BLOCK_TAGS and not self._in_table:
            self._flush_block()
            self._current_tag = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
        elif self._in_cell:
            self._cell_buf.append(data)
        elif not self._in_table:
            self._buf.append(data)


def parse_document_content(raw_text: str, mime_type: str = "text/plain", fallback_title: str = "") -> ParsedDocument:
    """Parse HTML, Markdown, or plain text into structured segments with stable locators."""
    lower_mime = (mime_type or "text/plain").lower()
    if "html" in lower_mime or re.search(r"<\s*(html|body|article|p|div|table)\b", raw_text[:1000], re.I):
        parser = _SafeHTMLDocumentParser()
        parser.feed(raw_text)
        parser._flush_block()
        title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip() or fallback_title
        segments: list[dict[str, Any]] = []
        p_idx = 0
        h_idx = 0
        for tag, text in parser.blocks:
            if tag.startswith("h") and len(tag) == 2 and tag[1].isdigit():
                h_idx += 1
                loc = f"{tag}:{h_idx}"
            else:
                p_idx += 1
                loc = f"p:{p_idx}"
            segments.append({"locator": loc, "kind": tag, "text": text})
        for tbl in parser.tables:
            tid = tbl["table_id"]
            for r_idx, row in enumerate(tbl["rows"], start=1):
                segments.append(
                    {
                        "locator": f"{tid}:row:{r_idx}",
                        "kind": "table_row",
                        "text": " | ".join(row),
                        "cells": row,
                    }
                )
        plain = "\n".join(seg["text"] for seg in segments)
        return ParsedDocument(
            title=title,
            meta=parser.meta,
            segments=segments,
            tables=parser.tables,
            plain_text=plain,
        )

    # Plain text / Markdown: split by non-empty paragraphs/lines and keep Markdown tables.
    segments = []
    tables: list[dict[str, Any]] = []
    lines = raw_text.replace("\r\n", "\n").split("\n")
    title = fallback_title
    p_idx = 0
    table_idx = 0
    table_rows: list[list[str]] = []
    para_buf: list[str] = []

    def flush_para() -> None:
        nonlocal p_idx
        if para_buf:
            text = re.sub(r"\s+", " ", " ".join(para_buf)).strip()
            para_buf.clear()
            if text:
                p_idx += 1
                segments.append({"locator": f"p:{p_idx}", "kind": "p", "text": text})

    def flush_table() -> None:
        nonlocal table_idx
        if table_rows:
            table_idx += 1
            tid = f"table:{table_idx}"
            tables.append({"table_id": tid, "rows": list(table_rows)})
            for r_idx, row in enumerate(table_rows, start=1):
                segments.append(
                    {
                        "locator": f"{tid}:row:{r_idx}",
                        "kind": "table_row",
                        "text": " | ".join(row),
                        "cells": row,
                    }
                )
            table_rows.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush_para()
            flush_table()
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            flush_para()
            if re.match(r"^\|[\s:\-|]+\|$", stripped):
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            table_rows.append(cells)
            continue
        flush_table()
        if stripped.startswith("#"):
            flush_para()
            heading = stripped.lstrip("#").strip()
            if not title:
                title = heading
            p_idx += 1
            segments.append({"locator": f"h:{p_idx}", "kind": "heading", "text": heading})
            continue
        para_buf.append(stripped)

    flush_para()
    flush_table()
    plain = "\n".join(seg["text"] for seg in segments)
    return ParsedDocument(title=title, meta={}, segments=segments, tables=tables, plain_text=plain)
