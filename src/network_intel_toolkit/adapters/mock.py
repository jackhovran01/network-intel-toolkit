"""Mock and composite search adapters."""

from __future__ import annotations

from typing import Any

from .base import FetchedDocument, SearchAdapter, SearchHit, SearchRequest
from .local_corpus import LocalCorpusAdapter


class MockSearchAdapter(LocalCorpusAdapter):
    """Deterministic fixture adapter for offline demos and unit tests."""

    def __init__(self, documents: list[dict[str, Any]] | None = None) -> None:
        super().__init__(documents or [], name="mock")


class CompositeAdapter:
    """Combines multiple adapters and deduplicates hits by URL."""

    name = "composite"

    def __init__(self, adapters: list[SearchAdapter]) -> None:
        self.adapters = list(adapters)
        classes: set[str] = set()
        for adapter in self.adapters:
            classes |= set(adapter.supported_source_classes)
        self.supported_source_classes = frozenset(classes)

    def search(self, request: SearchRequest) -> tuple[list[SearchHit], list[str]]:
        if not self.adapters:
            return [], ["no_search_adapters_configured"]
        hits: list[SearchHit] = []
        warnings: list[str] = []
        seen_urls: set[str] = set()
        for adapter in self.adapters:
            # Skip adapters that don't cover any requested source class.
            if request.source_classes and not (set(request.source_classes) & set(adapter.supported_source_classes)):
                continue
            adapter_hits, adapter_warnings = adapter.search(request)
            warnings.extend(adapter_warnings)
            for hit in adapter_hits:
                if hit.url in seen_urls:
                    continue
                seen_urls.add(hit.url)
                hits.append(hit)
                if len(hits) >= request.max_results:
                    return hits, warnings
        return hits, warnings

    def fetch(self, url: str, *, max_bytes: int = 10_000_000) -> FetchedDocument | None:
        for adapter in self.adapters:
            doc = adapter.fetch(url, max_bytes=max_bytes)
            if doc is not None:
                return doc
        return None
