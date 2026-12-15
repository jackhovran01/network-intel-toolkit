"""Configurable HTTP JSON search adapter for authorized external search APIs."""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from typing import Any

from ..models import SOURCE_CLASSES
from ..security import UnsafeURLError, extract_domain, safe_urlopen, validate_public_url
from .base import FetchedDocument, SearchHit, SearchRequest


class HttpJsonSearchAdapter:
    """Generic SearXNG / REST JSON search adapter configured via env vars.

    Reads:
      - ``NETINTEL_SEARCH_ENDPOINT``: e.g. ``https://searx.example/search``
      - ``NETINTEL_SEARCH_API_KEY``: optional Bearer token (never hardcoded)
      - ``NETINTEL_SEARCH_QUERY_PARAM``: query parameter name (default ``q``)
    """

    name = "http_json_search"

    def __init__(
        self,
        endpoint: str | None = None,
        api_key: str | None = None,
        query_param: str | None = None,
        supported_source_classes: set[str] | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.endpoint = endpoint or os.environ.get("NETINTEL_SEARCH_ENDPOINT")
        self.api_key = api_key if api_key is not None else os.environ.get("NETINTEL_SEARCH_API_KEY")
        self.query_param = query_param or os.environ.get("NETINTEL_SEARCH_QUERY_PARAM", "q")
        self.supported_source_classes = frozenset(supported_source_classes or {"web", "news"}) & SOURCE_CLASSES
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return bool(self.endpoint)

    def search(self, request: SearchRequest) -> tuple[list[SearchHit], list[str]]:
        if not self.endpoint:
            return [], ["http_search_adapter_unconfigured: set NETINTEL_SEARCH_ENDPOINT"]
        try:
            validate_public_url(self.endpoint, resolve_dns=True)
        except UnsafeURLError as exc:
            return [], [f"http_search_blocked_endpoint: {exc}"]

        q = request.query
        if request.domains:
            site_filter = " OR ".join(f"site:{d}" for d in request.domains[:5])
            q = f"({q}) ({site_filter})"

        params = {self.query_param: q, "format": "json"}
        if request.languages:
            params["language"] = request.languages[0]
        sep = "&" if "?" in self.endpoint else "?"
        url = f"{self.endpoint}{sep}{urllib.parse.urlencode(params)}"

        headers = {"User-Agent": "NetworkIntelToolkit/0.1", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(url, headers=headers)
        try:
            with safe_urlopen(
                req,
                timeout=self.timeout,
                max_redirects=5,
                resolve_dns=True,
                respect_robots=False,
                user_agent="NetworkIntelToolkit/0.1",
            ) as resp:
                payload = json.loads(resp.read(2_000_000).decode("utf-8", errors="replace"))
        except Exception as exc:
            return [], [f"http_search_failed: {type(exc).__name__}: {exc}"]

        items: list[dict[str, Any]] = []
        for key in ("results", "organic", "items", "data"):
            val = payload.get(key)
            if isinstance(val, list):
                items = val
                break

        hits: list[SearchHit] = []
        for item in items[: request.max_results]:
            hit_url = item.get("url") or item.get("link")
            if not hit_url:
                continue
            hits.append(
                SearchHit(
                    url=str(hit_url),
                    title=str(item.get("title") or hit_url),
                    snippet=str(item.get("content") or item.get("snippet") or ""),
                    publisher=str(item.get("publisher") or extract_domain(str(hit_url))),
                    source_class=str(item.get("source_class") or (request.source_classes[0] if request.source_classes else "web")),
                    published_at=item.get("publishedDate") or item.get("published_at") or item.get("date"),
                    language=str(item.get("language") or (request.languages[0] if request.languages else "und")),
                    query=request.query,
                    metadata={"adapter": self.name},
                )
            )
        return hits, []

    def fetch(self, url: str, *, max_bytes: int = 10_000_000) -> FetchedDocument | None:
        return None
