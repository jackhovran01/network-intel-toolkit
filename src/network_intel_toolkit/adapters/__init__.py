"""Pluggable search & document-fetch adapters."""

from .base import FetchedDocument, SearchAdapter, SearchHit, SearchRequest
from .http_search import HttpJsonSearchAdapter
from .local_corpus import LocalCorpusAdapter
from .mock import CompositeAdapter, MockSearchAdapter

__all__ = [
    "CompositeAdapter",
    "FetchedDocument",
    "HttpJsonSearchAdapter",
    "LocalCorpusAdapter",
    "MockSearchAdapter",
    "SearchAdapter",
    "SearchHit",
    "SearchRequest",
]
