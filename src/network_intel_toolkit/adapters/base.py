"""Abstract protocol and data structures for search/fetch connectors."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class SearchRequest:
    query: str
    source_classes: list[str]
    languages: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    time_from: str | None = None
    time_to: str | None = None
    max_results: int = 20


@dataclass
class SearchHit:
    url: str
    title: str
    snippet: str
    publisher: str = ""
    source_class: str = "web"
    reliability_class: str | None = None
    published_at: str | None = None
    event_date: str | None = None
    language: str = "und"
    jurisdiction: str | None = None
    query: str = ""
    source_family_hint: str | None = None
    access_status: str = "public"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "snippet": self.snippet,
            "publisher": self.publisher,
            "source_class": self.source_class,
            "reliability_class": self.reliability_class,
            "published_at": self.published_at,
            "event_date": self.event_date,
            "language": self.language,
            "jurisdiction": self.jurisdiction,
            "query": self.query,
            "source_family_hint": self.source_family_hint,
            "access_status": self.access_status,
            "metadata": self.metadata,
        }


@dataclass
class FetchedDocument:
    url: str
    status_code: int | None
    content: str
    mime_type: str = "text/html"
    title: str = ""
    publisher: str | None = None
    source_class: str | None = None
    reliability_class: str | None = None
    published_at: str | None = None
    event_date: str | None = None
    language: str | None = None
    jurisdiction: str | None = None
    source_family_hint: str | None = None
    access_status: str = "public"
    warning: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class SearchAdapter(Protocol):
    """Connector protocol implemented by local corpus, HTTP search API, or mock adapters."""

    name: str
    supported_source_classes: frozenset[str]

    def search(self, request: SearchRequest) -> tuple[list[SearchHit], list[str]]:
        """Execute a bounded search request; return ``(hits, warnings)``."""
        ...

    def fetch(self, url: str, *, max_bytes: int = 10_000_000) -> FetchedDocument | None:
        """Optionally return an authorized/fixture document matching ``url``."""
        ...
