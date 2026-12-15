"""Authorized local JSON corpus adapter for reproducible offline research and testing."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..models import SOURCE_CLASSES, date_in_range
from ..security import canonicalize_url, extract_domain
from .base import FetchedDocument, SearchHit, SearchRequest


def _tokenize_query(query: str) -> list[str]:
    # Split whitespace/punctuation and keep both ASCII tokens and CJK terms (2+ char chunks).
    raw_tokens = [t.strip().lower() for t in re.split(r"[\s,;|/\"'()（）]+", query) if t.strip()]
    tokens: list[str] = []
    for tok in raw_tokens:
        if len(tok) >= 2:
            tokens.append(tok)
            # For long CJK strings without spaces, include overlapping 2-char bigrams (stride 1) for full recall.
            if re.search(r"[\u4e00-\u9fff]", tok) and len(tok) > 2:
                for i in range(0, len(tok) - 1):
                    tokens.append(tok[i : i + 2])
    return list(dict.fromkeys(tokens))


class LocalCorpusAdapter:
    """Searches and serves documents from an authorized local JSON corpus file."""

    name = "local_corpus"

    def __init__(self, documents: list[dict[str, Any]], *, name: str = "local_corpus") -> None:
        self.name = name
        self._documents = list(documents)
        self._by_canon_url: dict[str, dict[str, Any]] = {}
        classes: set[str] = set()
        for doc in self._documents:
            url = doc.get("url", "")
            if url:
                self._by_canon_url[canonicalize_url(url)] = doc
            sc = doc.get("source_class")
            if sc in SOURCE_CLASSES:
                classes.add(sc)
        self.supported_source_classes = frozenset(classes or {"web"})

    @classmethod
    def from_json_file(cls, path: str | Path) -> "LocalCorpusAdapter":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        docs = raw.get("documents", raw) if isinstance(raw, dict) else raw
        if not isinstance(docs, list):
            raise ValueError("Corpus JSON must be a list of documents or {'documents': [...]}.")
        return cls(docs)

    def search(self, request: SearchRequest) -> tuple[list[SearchHit], list[str]]:
        tokens = _tokenize_query(request.query)
        allowed_classes = set(request.source_classes) if request.source_classes else None
        allowed_domains = {d.lower().lstrip(".") for d in request.domains} if request.domains else None
        allowed_langs = {lang.lower() for lang in request.languages} if request.languages else None

        scored: list[tuple[int, dict[str, Any]]] = []
        for doc in self._documents:
            sc = doc.get("source_class", "web")
            if allowed_classes and sc not in allowed_classes:
                continue
            url = doc.get("url", "")
            domain = extract_domain(url)
            if allowed_domains and not any(domain == d or domain.endswith(f".{d}") for d in allowed_domains):
                continue
            lang = (doc.get("language") or "und").lower()
            if allowed_langs and lang != "und" and lang not in allowed_langs:
                continue
            pub_date = doc.get("published_at") or doc.get("event_date")
            if not date_in_range(pub_date, request.time_from, request.time_to, include_undated=True):
                continue

            haystack = " ".join(
                str(doc.get(k, ""))
                for k in ("title", "snippet", "content", "publisher", "source_class", "url")
            ).lower()
            keywords = [str(kw).lower() for kw in doc.get("keywords", [])]
            haystack_all = f"{haystack} {' '.join(keywords)}"

            score = 0
            for tok in tokens:
                if tok in haystack_all:
                    score += 2 if tok in str(doc.get("title", "")).lower() else 1
            if score > 0:
                scored.append((score, doc))

        scored.sort(key=lambda item: (-item[0], str(item[1].get("published_at") or "")))
        hits: list[SearchHit] = []
        for _, doc in scored[: request.max_results]:
            content = str(doc.get("content", ""))
            snippet = str(doc.get("snippet") or content[:240])
            hits.append(
                SearchHit(
                    url=doc["url"],
                    title=doc.get("title", doc["url"]),
                    snippet=snippet,
                    publisher=doc.get("publisher", ""),
                    source_class=doc.get("source_class", "web"),
                    reliability_class=doc.get("reliability_class"),
                    published_at=doc.get("published_at"),
                    event_date=doc.get("event_date"),
                    language=doc.get("language", "und"),
                    jurisdiction=doc.get("jurisdiction"),
                    query=request.query,
                    source_family_hint=doc.get("source_family_hint"),
                    access_status=doc.get("access_status", "public"),
                    metadata={"adapter": self.name, "doc_id": doc.get("doc_id")},
                )
            )
        return hits, []

    def fetch(self, url: str, *, max_bytes: int = 10_000_000) -> FetchedDocument | None:
        doc = self._by_canon_url.get(canonicalize_url(url))
        if doc is None:
            return None
        content = str(doc.get("content", ""))
        encoded = content.encode("utf-8")
        warning = None
        if len(encoded) > max_bytes:
            content = encoded[:max_bytes].decode("utf-8", errors="ignore")
            warning = f"truncated_to_max_bytes:{max_bytes}"
        status_code = int(doc.get("status_code", 200))
        return FetchedDocument(
            url=doc["url"],
            status_code=status_code,
            content=content,
            mime_type=doc.get("mime_type", "text/plain"),
            title=doc.get("title", ""),
            publisher=doc.get("publisher"),
            source_class=doc.get("source_class"),
            reliability_class=doc.get("reliability_class"),
            published_at=doc.get("published_at"),
            event_date=doc.get("event_date"),
            language=doc.get("language"),
            jurisdiction=doc.get("jurisdiction"),
            source_family_hint=doc.get("source_family_hint"),
            access_status=doc.get("access_status", "public"),
            warning=warning,
            metadata={"adapter": self.name, "doc_id": doc.get("doc_id")},
        )
