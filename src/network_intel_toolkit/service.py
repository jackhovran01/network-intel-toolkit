"""Orchestration service implementing all 13 Network Intelligence Toolkit MCP tools."""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .adapters import CompositeAdapter, HttpJsonSearchAdapter, LocalCorpusAdapter, SearchAdapter, SearchRequest
from .extraction import extract_from_source
from .gaps import detect_gaps
from .graph_engine import build_graph_snapshot, expand_neighborhood, run_graph_algorithms
from .models import (
    RELIABILITY_WEIGHTS,
    SOURCE_CLASS_RELIABILITY,
    SOURCE_CLASSES,
    UNBUDGETED_TOOLS,
    build_envelope,
    canonical_json,
    new_id,
    parse_iso_date,
    sha256_bytes,
    sha256_text,
    utc_now_iso,
)
from .planner import evaluate_stopping_conditions, plan_frontier_tasks
from .ops import (
    detect_conflicts as _detect_conflicts,
    diff_cases as _diff_cases,
    fork_case as _fork_case,
    lint_graph as _lint_graph,
    merge_entities as _merge_entities,
)
from .reporting import export_report
from .resolution import resolve_mentions
from .schemas import validate_claim_record, validate_tool_input
from .security import (
    UnsafeURLError,
    assign_source_family_id,
    canonicalize_url,
    check_robots_txt,
    detect_access_block_signals,
    detect_prompt_injection_signals,
    extract_domain,
    parse_document_content,
    safe_urlopen,
    validate_public_url,
)
from .storage import SQLiteLedger
from .verification import verify_claim_evidence

logger = logging.getLogger(__name__)

_INTENT_STOPWORDS_RE = re.compile(
    r"(核实|检索|查找|寻找|定向检索|验证|补全|是否存在|相关主张|的公开|公开|记录|公告或|以及|相关事件|或关系|（反证）|\(.*?\))"
)


def _condense_query_intent(intent: str, max_len: int = 64) -> str:
    """Shorten natural-language sentence intents into concise search query keywords."""
    cleaned = _INTENT_STOPWORDS_RE.sub(" ", (intent or "").strip())
    cleaned = re.sub(r"[，。；：、'\"（）()]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        cleaned = (intent or "").strip()
    if len(cleaned) > max_len:
        parts = cleaned.split(" ")
        kept: list[str] = []
        total = 0
        for p in parts:
            if total + len(p) + (1 if kept else 0) > max_len and kept:
                break
            kept.append(p)
            total += len(p) + 1
        cleaned = " ".join(kept)[:max_len].strip()
    return cleaned


class NetworkIntelToolkit:
    """Implements all 13 MCP tools backed by SQLite ledger and pluggable adapters."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        adapter: SearchAdapter | None = None,
        *,
        respect_robots: bool = True,
        allow_live_fetch: bool = True,
        agent_id: str = "network-intel-agent",
    ) -> None:
        self.ledger = SQLiteLedger(db_path)
        self.adapter = adapter if adapter is not None else self._build_default_adapter()
        self.respect_robots = respect_robots
        self.allow_live_fetch = allow_live_fetch
        self.agent_id = agent_id

    @staticmethod
    def _build_default_adapter() -> SearchAdapter | None:
        http_adapter = HttpJsonSearchAdapter()
        if http_adapter.is_configured:
            return http_adapter
        return None

    @classmethod
    def from_corpus_file(
        cls,
        corpus_path: str | Path,
        db_path: str | Path = ":memory:",
        *,
        include_http_adapter: bool = False,
    ) -> "NetworkIntelToolkit":
        corpus = LocalCorpusAdapter.from_json_file(corpus_path)
        adapters: list[SearchAdapter] = [corpus]
        if include_http_adapter:
            http_ad = HttpJsonSearchAdapter()
            if http_ad.is_configured:
                adapters.append(http_ad)
        adapter: SearchAdapter = CompositeAdapter(adapters) if len(adapters) > 1 else corpus
        return cls(db_path=db_path, adapter=adapter, allow_live_fetch=include_http_adapter)

    def close(self) -> None:
        self.ledger.close()

    # ------------------------------------------------------------------
    # Unified dispatch with schema validation, budget & audit envelope
    # ------------------------------------------------------------------
    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = dict(arguments or {})
        case_id = payload.get("case_id")

        try:
            schema_errors = validate_tool_input(tool_name, payload)
        except KeyError as exc:
            env = build_envelope(
                tool_name=tool_name,
                input_payload=payload,
                status="error",
                case_id=case_id,
                data={"error": str(exc)},
                warnings=["unknown_tool"],
            )
            self._audit(env, payload)
            return env

        if schema_errors:
            env = build_envelope(
                tool_name=tool_name,
                input_payload=payload,
                status="error",
                case_id=case_id,
                data={"error": "input_validation_failed", "details": schema_errors},
                warnings=schema_errors,
            )
            self._audit(env, payload)
            return env

        # Validate case exists & check tool call budget for all tools except create_research_case
        case_record: dict[str, Any] | None = None
        if tool_name != "create_research_case":
            case_record = self.ledger.get_case(str(case_id))
            if case_record is None:
                env = build_envelope(
                    tool_name=tool_name,
                    input_payload=payload,
                    status="error",
                    case_id=str(case_id),
                    data={"error": "case_not_found", "case_id": case_id},
                    warnings=[f"case_not_found:{case_id}"],
                )
                self._audit(env, payload)
                return env
            if tool_name not in UNBUDGETED_TOOLS:
                if case_record["tool_calls_used"] >= case_record["tool_call_budget"]:
                    env = build_envelope(
                        tool_name=tool_name,
                        input_payload=payload,
                        status="error",
                        case_id=str(case_id),
                        data={
                            "error": "tool_call_budget_exhausted",
                            "tool_calls_used": case_record["tool_calls_used"],
                            "tool_call_budget": case_record["tool_call_budget"],
                        },
                        warnings=["tool_call_budget_exhausted"],
                    )
                    self._audit(env, payload)
                    return env

        handler = getattr(self, f"_tool_{tool_name}")
        try:
            status, data, warnings, resolved_case_id = handler(payload, case_record)
        except Exception as exc:
            env = build_envelope(
                tool_name=tool_name,
                input_payload=payload,
                status="error",
                case_id=case_id,
                data={"error": type(exc).__name__, "message": str(exc)},
                warnings=[f"execution_error:{type(exc).__name__}"],
            )
            self._audit(env, payload)
            return env

        if resolved_case_id and tool_name not in UNBUDGETED_TOOLS:
            self.ledger.increment_tool_calls(resolved_case_id, 1)

        env = build_envelope(
            tool_name=tool_name,
            input_payload=payload,
            status=status,
            case_id=resolved_case_id,
            data=data,
            warnings=warnings,
        )
        self._audit(env, payload)
        return env

    def _audit(self, env: dict[str, Any], payload: dict[str, Any]) -> None:
        audit = env["audit"]
        summary_keys = [k for k in payload.keys() if k != "claim_records"][:8]
        summary = f"keys={summary_keys}; status={env['status']}"
        try:
            self.ledger.append_audit(
                activity_id=audit["activity_id"],
                case_id=env.get("case_id"),
                tool_name=audit["tool_name"],
                input_hash=audit["input_hash"],
                input_summary=summary,
                status=env["status"],
                result_id=env.get("result_id"),
                executed_at=audit["executed_at"],
                agent_id=self.agent_id,
            )
        except Exception as exc:
            logger.warning("Failed to append audit record for tool=%s case_id=%s: %s", audit.get("tool_name"), env.get("case_id"), exc)

    def _compute_coverage(self, case_record: dict[str, Any]) -> dict[str, Any]:
        case_id = case_record["case_id"]
        allowed = list(case_record.get("allowed_source_classes") or [])
        sources = self.ledger.list_sources(case_id, include_text=False)
        access_counts: dict[str, int] = {}
        rel_counts: dict[str, int] = {}
        class_counts: dict[str, int] = {}
        families: set[str] = set()
        for s in sources:
            acc = s.get("access_status", "unknown")
            access_counts[acc] = access_counts.get(acc, 0) + 1
            rel = s.get("reliability_class", "unknown")
            rel_counts[rel] = rel_counts.get(rel, 0) + 1
            sc = s.get("source_class") or "web"
            if acc in {"public", "authorized"}:
                class_counts[sc] = class_counts.get(sc, 0) + 1
            if s.get("source_family_id"):
                families.add(s["source_family_id"])
        covered = sorted(class_counts.keys())
        uncovered = [c for c in allowed if c not in class_counts]
        return {
            "allowed_source_classes": allowed,
            "covered_classes": covered,
            "uncovered_classes": uncovered,
            "counts_by_class": class_counts,
            "access_status_counts": access_counts,
            "reliability_counts": rel_counts,
            "distinct_source_families": len(families),
            "total_sources": len(sources),
        }

    # ------------------------------------------------------------------
    # Tool 1: create_research_case
    # ------------------------------------------------------------------
    def _tool_create_research_case(
        self, args: dict[str, Any], _case: dict[str, Any] | None
    ) -> tuple[str, dict[str, Any], list[str], str]:
        core_name = args["core_name"].strip()
        core_type = args["core_type"]
        case_id = new_id("CASE")
        core_entity_id = new_id("ENT-CORE", f"{case_id}:{core_name}")
        allowed_classes = args.get("allowed_source_classes") or sorted(SOURCE_CLASSES)
        max_rounds = int(args.get("max_rounds", 5))
        tool_call_budget = int(args.get("tool_call_budget", 100))

        self.ledger.create_case(
            {
                "case_id": case_id,
                "core_entity_id": core_entity_id,
                "core_name": core_name,
                "core_type": core_type,
                "jurisdiction": args.get("jurisdiction"),
                "research_objective": args["research_objective"],
                "time_range": args.get("time_range"),
                "allowed_source_classes": allowed_classes,
                "max_rounds": max_rounds,
                "current_round": 0,
                "tool_call_budget": tool_call_budget,
                "tool_calls_used": 0,
            }
        )

        # Known identifiers allow initial confirmed status; otherwise probable pending official verification.
        known_ids = args.get("known_identifiers") or []
        initial_res = "confirmed" if known_ids else "probable"
        domain = None
        for ident in known_ids:
            if str(ident.get("type", "")).upper() == "DOMAIN":
                domain = str(ident.get("value", "")).lower()

        self.ledger.upsert_entity(
            case_id,
            {
                "entity_id": core_entity_id,
                "entity_type": core_type,
                "canonical_name": core_name,
                "aliases": args.get("known_aliases") or [],
                "identifiers": known_ids,
                "jurisdiction": args.get("jurisdiction"),
                "domain": domain,
                "resolution_status": initial_res,
                "resolution_evidence_ids": [],
                "is_core": True,
                "metadata": {"fixed_core": True},
            },
        )
        self.ledger.save_graph_snapshot(
            case_id,
            new_id("SNAP", f"{case_id}:r0"),
            "round_0_init",
            0,
            build_graph_snapshot(self.ledger.list_entities(case_id), [], [], []),
        )
        warnings: list[str] = []
        if not known_ids:
            warnings.append("core_entity_missing_strong_identifiers: recommend verifying registry ID in Round 1")
        return (
            "complete",
            {
                "case_id": case_id,
                "core_entity_id": core_entity_id,
                "core_name": core_name,
                "core_type": core_type,
                "core_resolution_status": initial_res,
                "allowed_source_classes": allowed_classes,
                "max_rounds": max_rounds,
                "tool_call_budget": tool_call_budget,
                "next_recommended_action": "Call plan_next_round or search_frontier to begin Round 1.",
            },
            warnings,
            case_id,
        )

    # ------------------------------------------------------------------
    # Tool 2: search_frontier
    # ------------------------------------------------------------------
    def _tool_search_frontier(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        allowed_set = set(case["allowed_source_classes"])
        requested_classes = list(args["source_classes"])
        permitted_classes = [sc for sc in requested_classes if sc in allowed_set]
        disallowed_classes = [sc for sc in requested_classes if sc not in allowed_set]

        warnings: list[str] = []
        if disallowed_classes:
            warnings.append(f"disallowed_source_classes_skipped: {disallowed_classes}")
        if not permitted_classes:
            return (
                "error",
                {"error": "no_permitted_source_classes", "disallowed": disallowed_classes},
                warnings,
                case_id,
            )

        if self.adapter is None:
            warnings.append("no_search_adapter_configured: set NETINTEL_SEARCH_ENDPOINT or attach LocalCorpusAdapter")
            return (
                "partial",
                {
                    "round_id": args.get("round_id"),
                    "frontier_task_id": args.get("frontier_task_id"),
                    "executed_queries": [],
                    "candidate_sources": [],
                    "uncovered_source_classes": permitted_classes,
                    "note": "No search connector configured; returning empty candidate list without fabricating results.",
                },
                warnings,
                case_id,
            )

        max_queries = int(args.get("max_queries", 10))
        if args.get("frontier_task_id"):
            task_rec = self.ledger.get_frontier_task(case_id, args["frontier_task_id"])
            if task_rec:
                task_max_q = int(task_rec.get("max_queries", max_queries))
                task_budget_tc = int((task_rec.get("budget") or {}).get("tool_calls", task_max_q))
                effective_cap = min(max_queries, task_max_q, max(1, task_budget_tc))
                if effective_cap < max_queries:
                    warnings.append(f"max_queries_capped_by_task_budget:{max_queries}->{effective_cap}")
                    max_queries = effective_cap
        max_results = int(args.get("max_results_per_query", 20))
        time_range = args.get("time_range") or case.get("time_range") or {}
        target_ids = list(args["target_entity_ids"])
        query_intents = list(args["query_intents"])

        # Build concrete bounded queries from target entities (canonical names, aliases, IDs) + condensed intents
        entities = [self.ledger.get_entity(case_id, eid) for eid in target_ids]
        entities = [e for e in entities if e is not None]
        entity_terms: list[str] = []
        for ent in entities:
            entity_terms.append(ent["canonical_name"])
            for alias in ent.get("aliases", [])[:2]:
                entity_terms.append(alias)
            for ident in ent.get("identifiers", [])[:1]:
                if ident.get("value"):
                    entity_terms.append(str(ident["value"]))
        entity_terms = list(dict.fromkeys(entity_terms)) or target_ids

        queries: list[str] = []
        for intent in query_intents:
            condensed = _condense_query_intent(intent)
            for term in entity_terms[:3]:
                q = f"{term} {condensed}" if term not in condensed else condensed
                if q not in queries:
                    queries.append(q)
                if len(queries) >= max_queries:
                    break
            if len(queries) >= max_queries:
                break
        if len(queries) < max_queries:
            for term in entity_terms:
                if term not in queries:
                    queries.append(term)
                if len(queries) >= max_queries:
                    break

        all_hits: list[dict[str, Any]] = []
        seen_canon: set[str] = set()
        hit_classes: set[str] = set()
        existing_sources = self.ledger.list_sources(case_id)

        for q in queries[:max_queries]:
            req = SearchRequest(
                query=q,
                source_classes=permitted_classes,
                languages=list(args.get("languages") or []),
                domains=list(args.get("domains") or []),
                time_from=time_range.get("from"),
                time_to=time_range.get("to"),
                max_results=max_results,
            )
            hits, ad_warnings = self.adapter.search(req)
            warnings.extend(ad_warnings)
            for h in hits:
                canon = canonicalize_url(h.url)
                if canon in seen_canon:
                    continue
                seen_canon.add(canon)
                fam_id, fam_reason = assign_source_family_id(
                    url=h.url,
                    title=h.title,
                    text=h.snippet,
                    publisher=h.publisher,
                    existing_sources=existing_sources,
                    explicit_family_hint=h.source_family_hint,
                )
                d = h.to_dict()
                d["canonical_url"] = canon
                d["source_family_id_hint"] = fam_id
                d["source_family_reason"] = fam_reason
                d["reliability_class_hint"] = (
                    h.reliability_class or SOURCE_CLASS_RELIABILITY.get(h.source_class, "unknown")
                )
                hit_classes.add(h.source_class)
                all_hits.append(d)

        uncovered = [sc for sc in permitted_classes if sc not in hit_classes]
        search_id = new_id("SRCH")
        self.ledger.log_search(
            case_id=case_id,
            search_id=search_id,
            round_id=args.get("round_id"),
            frontier_task_id=args.get("frontier_task_id"),
            source_classes=permitted_classes,
            queries=queries[:max_queries],
            result_count=len(all_hits),
            uncovered_classes=uncovered,
        )
        if args.get("frontier_task_id"):
            self.ledger.mark_frontier_task_status(case_id, args["frontier_task_id"], "completed")

        status = "partial" if (warnings and not all_hits) else "complete"
        return (
            status,
            {
                "search_id": search_id,
                "round_id": args.get("round_id"),
                "frontier_task_id": args.get("frontier_task_id"),
                "executed_queries": queries[:max_queries],
                "candidate_source_count": len(all_hits),
                "candidate_sources": all_hits,
                "covered_source_classes": sorted(hit_classes),
                "uncovered_source_classes": uncovered,
                "reminder": "Candidate sources are NOT conclusions; call fetch_source and extract_evidence before committing claims.",
            },
            list(dict.fromkeys(warnings)),
            case_id,
        )

    # ------------------------------------------------------------------
    # Tool 3: fetch_source
    # ------------------------------------------------------------------
    def _tool_fetch_source(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        url = args["url"].strip()
        fetch_mode = args.get("fetch_mode", "text")
        max_bytes = int(args.get("max_bytes", 10_000_000))
        warnings: list[str] = []

        # Strict URL scheme + SSRF validation before ANY fetch attempt!
        try:
            validate_public_url(url, resolve_dns=False)
        except UnsafeURLError as exc:
            return (
                "error",
                {"url": url, "access_status": "blocked", "error": f"unsafe_url_blocked: {exc}"},
                [f"unsafe_url_blocked:{exc}"],
                case_id,
            )

        canon = canonicalize_url(url)
        existing_by_url = self.ledger.get_source_by_canonical_url(case_id, canon)
        source_id = args.get("source_id") or (existing_by_url["source_id"] if existing_by_url else new_id("SRC", f"{case_id}:{canon}"))

        # 1. Try configured authorized adapter first (e.g., LocalCorpusAdapter)
        fetched_doc = self.adapter.fetch(url, max_bytes=max_bytes) if self.adapter is not None else None
        status_code: int | None = None
        raw_content = ""
        mime_type = "text/plain"
        title = ""
        publisher: str | None = None
        source_class = "web"
        reliability_class: str | None = None
        published_at: str | None = None
        event_date: str | None = None
        language = "und"
        jurisdiction: str | None = None
        family_hint: str | None = None
        access_status = "public"
        extra_meta: dict[str, Any] = {}

        if fetched_doc is not None:
            status_code = fetched_doc.status_code
            raw_content = fetched_doc.content
            mime_type = fetched_doc.mime_type
            title = fetched_doc.title
            publisher = fetched_doc.publisher
            source_class = fetched_doc.source_class or "web"
            reliability_class = fetched_doc.reliability_class
            published_at = fetched_doc.published_at
            event_date = fetched_doc.event_date
            language = fetched_doc.language or "und"
            jurisdiction = fetched_doc.jurisdiction
            family_hint = fetched_doc.source_family_hint
            access_status = fetched_doc.access_status
            extra_meta = dict(fetched_doc.metadata)
            if fetched_doc.warning:
                warnings.append(fetched_doc.warning)
            allowed_classes = set(case.get("allowed_source_classes") or [])
            if allowed_classes and source_class not in allowed_classes:
                return (
                    "error",
                    {
                        "source_id": source_id,
                        "url": url,
                        "source_class": source_class,
                        "access_status": "blocked",
                        "error": f"source_class_disallowed_by_case:{source_class}",
                    },
                    [f"source_class_disallowed:{source_class}"],
                    case_id,
                )
        elif not self.allow_live_fetch:
            return (
                "partial",
                {
                    "source_id": source_id,
                    "url": url,
                    "canonical_url": canon,
                    "access_status": "unavailable",
                    "reason": "live_fetch_disabled_and_url_not_in_corpus",
                },
                ["live_fetch_disabled"],
                case_id,
            )
        else:
            allowed_classes = set(case.get("allowed_source_classes") or [])
            if allowed_classes and "web" not in allowed_classes:
                return (
                    "error",
                    {
                        "source_id": source_id,
                        "url": url,
                        "source_class": "web",
                        "access_status": "blocked",
                        "error": "source_class_disallowed_by_case:web",
                    },
                    ["source_class_disallowed:web"],
                    case_id,
                )
            # Live public HTTP/HTTPS fetch with DNS SSRF check + per-hop redirect SSRF & robots.txt guard
            try:
                validate_public_url(url, resolve_dns=True)
            except UnsafeURLError as exc:
                return (
                    "error",
                    {"url": url, "access_status": "blocked", "error": f"dns_ssrf_blocked: {exc}"},
                    [f"dns_ssrf_blocked:{exc}"],
                    case_id,
                )
            if self.respect_robots:
                allowed, note = check_robots_txt(url)
                extra_meta["robots_note"] = note
                if not allowed:
                    rec = {
                        "source_id": source_id,
                        "url": url,
                        "canonical_url": canon,
                        "title": url,
                        "publisher": extract_domain(url),
                        "source_class": "web",
                        "source_type": "web",
                        "retrieved_at": utc_now_iso(),
                        "content_hash": sha256_text(""),
                        "access_status": "blocked",
                        "reliability_class": "unknown",
                        "text_content": "",
                        "segments": [],
                        "tables": [],
                        "metadata": extra_meta,
                    }
                    self.ledger.upsert_source(case_id, rec)
                    return (
                        "partial",
                        {"source_id": source_id, "url": url, "access_status": "blocked", "reason": note},
                        [note],
                        case_id,
                    )

            req = urllib.request.Request(url, headers={"User-Agent": "NetworkIntelToolkit/0.1 (+public-research)"})
            try:
                with safe_urlopen(
                    req,
                    timeout=15,
                    max_redirects=5,
                    resolve_dns=True,
                    respect_robots=self.respect_robots,
                    user_agent="NetworkIntelToolkit/0.1 (+public-research)",
                ) as resp:
                    status_code = getattr(resp, "status", 200)
                    mime_type = resp.headers.get_content_type() or "text/html"
                    raw_bytes = resp.read(max_bytes + 1)
                    if len(raw_bytes) > max_bytes:
                        raw_bytes = raw_bytes[:max_bytes]
                        warnings.append(f"truncated_to_max_bytes:{max_bytes}")
                    charset = resp.headers.get_content_charset() or "utf-8"
                    raw_content = raw_bytes.decode(charset, errors="replace")
            except UnsafeURLError as exc:
                return (
                    "error",
                    {"url": url, "access_status": "blocked", "error": f"unsafe_redirect_blocked: {exc}"},
                    [f"unsafe_redirect_blocked:{exc}"],
                    case_id,
                )
            except urllib.error.HTTPError as exc:
                status_code = exc.code
                raw_content = ""
                warnings.append(f"http_error:{exc.code}")
            except Exception as exc:
                return (
                    "partial",
                    {
                        "source_id": source_id,
                        "url": url,
                        "canonical_url": canon,
                        "access_status": "unavailable",
                        "error": f"{type(exc).__name__}: {exc}",
                    },
                    [f"fetch_failed:{type(exc).__name__}"],
                    case_id,
                )

        # Detect access blocks / paywalls / CAPTCHAs — never bypass!
        blocked, block_reason = detect_access_block_signals(status_code, raw_content)
        if blocked or access_status == "blocked":
            final_access = "blocked"
            reason = block_reason or "source_marked_blocked"
            warnings.append(reason)
            rec = {
                "source_id": source_id,
                "url": url,
                "canonical_url": canon,
                "title": title or url,
                "publisher": publisher or extract_domain(url),
                "source_class": source_class,
                "source_type": source_class,
                "published_at": parse_iso_date(published_at),
                "event_date": parse_iso_date(event_date),
                "retrieved_at": utc_now_iso(),
                "language": language,
                "jurisdiction": jurisdiction,
                "mime_type": mime_type,
                "source_family_id": None,
                "content_hash": sha256_text(""),
                "access_status": final_access,
                "reliability_class": reliability_class or SOURCE_CLASS_RELIABILITY.get(source_class, "unknown"),
                "text_content": "",
                "segments": [],
                "tables": [],
                "metadata": {**extra_meta, "status_code": status_code, "block_reason": reason},
            }
            self.ledger.upsert_source(case_id, rec)
            return (
                "partial",
                {
                    "source_id": source_id,
                    "url": url,
                    "canonical_url": canon,
                    "status_code": status_code,
                    "access_status": final_access,
                    "block_reason": reason,
                    "note": "Access restriction encountered; toolkit does not bypass logins, paywalls, or CAPTCHAs.",
                },
                warnings,
                case_id,
            )

        parsed = parse_document_content(raw_content, mime_type=mime_type, fallback_title=title)
        if not published_at:
            for meta_key in ("article:published_time", "publishdate", "pubdate", "date", "dc.date"):
                if meta_key in parsed.meta:
                    published_at = parse_iso_date(parsed.meta[meta_key])
                    if published_at:
                        break
        final_title = title or parsed.title or url
        plain_text = parsed.plain_text if fetch_mode != "metadata" else ""
        content_hash = sha256_bytes(raw_content.encode("utf-8"))

        # Flag prompt-injection patterns in fetched untrusted content
        inj_hits = detect_prompt_injection_signals(parsed.plain_text)
        if inj_hits:
            warnings.append(f"untrusted_prompt_injection_detected:{len(inj_hits)}")
            extra_meta["prompt_injection_signals"] = inj_hits

        other_sources = [s for s in self.ledger.list_sources(case_id) if s["source_id"] != source_id]
        fam_id, fam_reason = assign_source_family_id(
            url=url,
            title=final_title,
            text=parsed.plain_text,
            publisher=publisher,
            existing_sources=other_sources,
            explicit_family_hint=family_hint,
        )
        final_rel = reliability_class or SOURCE_CLASS_RELIABILITY.get(source_class, "unknown")

        source_record = {
            "source_id": source_id,
            "url": url,
            "canonical_url": canon,
            "title": final_title,
            "publisher": publisher or extract_domain(url),
            "source_class": source_class,
            "source_type": source_class,
            "published_at": parse_iso_date(published_at),
            "event_date": parse_iso_date(event_date),
            "retrieved_at": utc_now_iso(),
            "language": language,
            "jurisdiction": jurisdiction,
            "mime_type": mime_type,
            "source_family_id": fam_id,
            "content_hash": content_hash,
            "access_status": access_status,
            "reliability_class": final_rel,
            "text_content": plain_text,
            "segments": parsed.segments if fetch_mode != "metadata" else [],
            "tables": parsed.tables if fetch_mode != "metadata" else [],
            "metadata": {**extra_meta, "status_code": status_code, "source_family_reason": fam_reason},
        }
        self.ledger.upsert_source(case_id, source_record)

        return (
            "complete",
            {
                "source_id": source_id,
                "url": url,
                "canonical_url": canon,
                "title": final_title,
                "publisher": source_record["publisher"],
                "source_class": source_class,
                "reliability_class": final_rel,
                "source_family_id": fam_id,
                "source_family_reason": fam_reason,
                "published_at": source_record["published_at"],
                "event_date": source_record["event_date"],
                "retrieved_at": source_record["retrieved_at"],
                "mime_type": mime_type,
                "content_hash": content_hash,
                "access_status": access_status,
                "segment_count": len(source_record["segments"]),
                "table_count": len(source_record["tables"]),
                "segments_preview": source_record["segments"][:5],
            },
            warnings,
            case_id,
        )

    # ------------------------------------------------------------------
    # Tool 4: extract_evidence
    # ------------------------------------------------------------------
    def _tool_extract_evidence(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        source_id = args["source_id"]
        src = self.ledger.get_source(case_id, source_id)
        if src is None:
            return "error", {"error": "source_not_found", "source_id": source_id}, [f"source_not_found:{source_id}"], case_id
        if src["access_status"] not in {"public", "authorized"} or not (src.get("segments") or src.get("text_content")):
            return (
                "partial",
                {
                    "source_id": source_id,
                    "access_status": src["access_status"],
                    "note": "No accessible text content available for evidence extraction.",
                    "evidence_records": [],
                    "entities": [],
                    "events": [],
                    "claims": [],
                },
                ["source_has_no_accessible_text"],
                case_id,
            )

        known_entities = self.ledger.list_entities(case_id)
        extracted = extract_from_source(
            source=src,
            extract_types=list(args["extract_types"]),
            known_entities=known_entities,
            focus_entity_ids=args.get("focus_entity_ids"),
            language=args.get("language"),
            extraction_agent=self.agent_id,
        )
        # Stage evidence records into ledger so commit_graph_updates & verify_claim can reference by ID.
        for ev in extracted["evidence_records"]:
            self.ledger.upsert_evidence(case_id, ev)

        warnings = list(extracted.pop("warnings", []))
        return "complete", extracted, warnings, case_id

    # ------------------------------------------------------------------
    # Tool 5: resolve_entities
    # ------------------------------------------------------------------
    def _tool_resolve_entities(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        existing = self.ledger.list_entities(case_id)
        threshold = float(args.get("auto_merge_threshold", 0.98))
        res = resolve_mentions(
            mentions=list(args["mentions"]),
            existing_entities=existing,
            auto_merge_threshold=threshold,
        )
        warnings = list(res.pop("warnings", []))
        return "complete", res, warnings, case_id

    # ------------------------------------------------------------------
    # Tool 6: commit_graph_updates (idempotent, schema-checked)
    # ------------------------------------------------------------------
    def _tool_commit_graph_updates(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        idem_key = args["idempotency_key"]
        cached = self.ledger.get_idempotency(case_id, idem_key)
        if cached is not None:
            return "complete", {**cached, "idempotent_replay": True}, ["idempotent_replay"], case_id

        warnings: list[str] = []
        rejected_claims: list[dict[str, Any]] = []
        new_entities = 0
        new_events = 0
        new_verified = 0
        new_supported = 0
        new_candidates = 0
        committed_claims = 0

        # Validate referenced source_ids and evidence_ids exist (batched — no N+1 queries!)
        all_sources_map = {
            s["source_id"]: s for s in self.ledger.list_sources(case_id, include_text=False)
        }
        existing_source_ids = set(all_sources_map.keys())
        missing_sources = [sid for sid in args.get("source_ids", []) if sid not in existing_source_ids]
        if missing_sources:
            warnings.append(f"unfetched_source_ids_ignored:{missing_sources}")

        existing_evidence = {e["evidence_id"]: e for e in self.ledger.list_evidence(case_id)}
        missing_evidence = [eid for eid in args.get("evidence_ids", []) if eid not in existing_evidence]
        if missing_evidence:
            warnings.append(f"missing_evidence_ids:{missing_evidence}")

        # Track previously committed source_ids so round_metrics never double-count sources across commits.
        previously_committed_sources: set[str] = set()
        for snap in self.ledger.list_graph_snapshots(case_id):
            previously_committed_sources.update(snap.get("snapshot", {}).get("committed_sources", []))

        # 1. Entities (protect immutable core_entity_id!)
        for ent in args.get("entity_records", []):
            if not isinstance(ent, dict) or not ent.get("entity_id") or not ent.get("canonical_name"):
                warnings.append(f"invalid_entity_record_skipped:{ent}")
                continue
            if ent["entity_id"] == case["core_entity_id"]:
                ent = {**ent, "is_core": True, "entity_type": case["core_type"]}
            inserted = self.ledger.upsert_entity(case_id, {**ent, "entity_type": ent.get("entity_type", "other")}, commit=False)
            if inserted:
                new_entities += 1

        # 2. Events
        for evt in args.get("event_records", []):
            if not isinstance(evt, dict) or not evt.get("event_id") or not evt.get("title"):
                warnings.append(f"invalid_event_record_skipped:{evt}")
                continue
            inserted = self.ledger.upsert_event(case_id, evt, commit=False)
            if inserted:
                new_events += 1

        # 3. Claims — strictly validate against claim.schema.json + evidence existence + verification gate!
        for claim in args.get("claim_records", []):
            if not isinstance(claim, dict):
                rejected_claims.append({"claim": claim, "reason": "not_an_object"})
                continue
            schema_errs = validate_claim_record(claim)
            if schema_errs:
                rejected_claims.append({"claim_id": claim.get("claim_id"), "reason": "claim_schema_invalid", "errors": schema_errs})
                warnings.append(f"claim_schema_rejected:{claim.get('claim_id')}")
                continue
            ev_ids = claim.get("evidence_ids") or []
            unknown_evs = [eid for eid in ev_ids if eid not in existing_evidence]
            if unknown_evs:
                rejected_claims.append({"claim_id": claim["claim_id"], "reason": "unknown_evidence_ids", "missing": unknown_evs})
                warnings.append(f"claim_missing_evidence_rejected:{claim['claim_id']}")
                continue

            claim_to_store = dict(claim)
            ev_objs = [existing_evidence[eid] for eid in ev_ids]
            support_evs = [ev for ev in ev_objs if ev.get("support_type") == "supports"]
            contra_evs = [ev for ev in ev_objs if ev.get("support_type") == "contradicts"]
            linked_sources = [all_sources_map[ev["source_id"]] for ev in support_evs if ev["source_id"] in all_sources_map]
            # Always derive independent_source_families from persisted supporting sources (never trust forged family IDs).
            fams = sorted({s["source_family_id"] for s in linked_sources if s.get("source_family_id")})
            claim_to_store["independent_source_families"] = fams

            # Server-side Fact Graph gate: prevent promoting unverified/weak/contradicted evidence directly as 'verified'
            if claim_to_store["claim_status"] == "verified":
                publishers = {
                    (s.get("publisher") or extract_domain(s.get("url", ""))).strip().lower()
                    for s in linked_sources
                    if (s.get("publisher") or extract_domain(s.get("url", ""))).strip()
                }
                has_official_primary = any(s.get("reliability_class") == "official_primary" for s in linked_sources)
                best_rel = max((RELIABILITY_WEIGHTS.get(s.get("reliability_class", "unknown"), 0.3) for s in linked_sources), default=0.0)
                if contra_evs or claim_to_store.get("counter_evidence_ids"):
                    claim_to_store["claim_status"] = "contradicted" if (contra_evs and not support_evs) else "supported"
                    warnings.append(f"verified_downgraded_contradicting_evidence:{claim_to_store['claim_id']}")
                elif not support_evs:
                    claim_to_store["claim_status"] = "unresolved"
                    warnings.append(f"verified_downgraded_no_supporting_evidence:{claim_to_store['claim_id']}")
                elif best_rel < 0.7:
                    claim_to_store["claim_status"] = "supported"
                    warnings.append(f"verified_downgraded_low_reliability:{claim_to_store['claim_id']}")
                elif len(fams) < 2 and not has_official_primary:
                    claim_to_store["claim_status"] = "supported"
                    warnings.append(f"verified_downgraded_insufficient_independence:{claim_to_store['claim_id']}")
                elif len(fams) >= 2 and len(publishers) < 2 and not has_official_primary:
                    claim_to_store["claim_status"] = "supported"
                    warnings.append(f"verified_downgraded_same_publisher:{claim_to_store['claim_id']}")

            prev = self.ledger.get_claim(case_id, claim_to_store["claim_id"])
            inserted = self.ledger.upsert_claim(case_id, claim_to_store, commit=False)
            committed_claims += 1
            st = claim_to_store["claim_status"]
            if st == "verified" and (inserted or (prev and prev["claim_status"] != "verified")):
                new_verified += 1
            elif st == "supported" and (inserted or (prev and prev["claim_status"] != "supported")):
                new_supported += 1

        # 4. Candidate links — persisted strictly in candidate_links table (NEVER Fact Graph!)
        for cl in args.get("candidate_links", []):
            if not isinstance(cl, dict) or not cl.get("source_entity_id") or not cl.get("target_entity_id"):
                warnings.append(f"invalid_candidate_link_skipped:{cl}")
                continue
            cand = dict(cl)
            cand.setdefault(
                "candidate_id",
                new_id("CND", f"{cand['source_entity_id']}:{cand['target_entity_id']}"),
            )
            inserted = self.ledger.upsert_candidate_link(case_id, cand, commit=False)
            if inserted:
                new_candidates += 1

        self.ledger.commit()

        # Update round delta metrics & save snapshot (deduplicating committed source IDs!)
        round_num = max(1, int(case.get("current_round", 0)))
        if case.get("current_round", 0) == 0:
            self.ledger.set_current_round(case_id, 1)
        valid_req_sources = {sid for sid in args.get("source_ids", []) if sid in existing_source_ids}
        newly_committed_sources = valid_req_sources - previously_committed_sources
        new_src_count = len(newly_committed_sources)
        self.ledger.add_round_delta(
            case_id,
            round_num,
            new_entities=new_entities,
            new_events=new_events,
            new_verified_claims=new_verified,
            new_supported_claims=new_supported,
            new_sources=new_src_count,
        )
        snap_payload = build_graph_snapshot(
            self.ledger.list_entities(case_id),
            self.ledger.list_events(case_id),
            self.ledger.list_claims(case_id),
            self.ledger.list_candidate_links(case_id),
        )
        snap_payload["committed_sources"] = sorted(previously_committed_sources | valid_req_sources)
        snap_id = new_id("SNAP", f"{case_id}:{idem_key}")
        self.ledger.save_graph_snapshot(
            case_id,
            snap_id,
            f"commit:{idem_key}",
            round_num,
            snap_payload,
        )

        result = {
            "idempotency_key": idem_key,
            "idempotent_replay": False,
            "snapshot_id": snap_id,
            "committed": {
                "new_entities": new_entities,
                "new_events": new_events,
                "claims_committed": committed_claims,
                "new_verified_claims": new_verified,
                "new_supported_claims": new_supported,
                "new_candidate_links": new_candidates,
            },
            "rejected_claims": rejected_claims,
        }
        self.ledger.save_idempotency(case_id, idem_key, result)
        status = "partial" if rejected_claims else "complete"
        return status, result, warnings, case_id

    # ------------------------------------------------------------------
    # Tool 7: expand_graph
    # ------------------------------------------------------------------
    def _tool_expand_graph(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        data = expand_neighborhood(
            entities=self.ledger.list_entities(case_id),
            events=self.ledger.list_events(case_id),
            claims=self.ledger.list_claims(case_id),
            seed_entity_ids=list(args["seed_entity_ids"]),
            max_hops=int(args.get("max_hops", 2)),
            entity_types=args.get("entity_types"),
            relation_types=args.get("relation_types"),
            claim_statuses=args.get("claim_statuses"),
            time_range=args.get("time_range"),
            max_nodes=int(args.get("max_nodes", 500)),
        )
        warnings = ["neighborhood_truncated_at_max_nodes"] if data["truncated"] else []
        return "complete", data, warnings, case_id

    # ------------------------------------------------------------------
    # Tool 8: analyze_graph
    # ------------------------------------------------------------------
    def _tool_analyze_graph(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        result = run_graph_algorithms(
            entities=self.ledger.list_entities(case_id),
            events=self.ledger.list_events(case_id),
            claims=self.ledger.list_claims(case_id),
            algorithms=list(args["algorithms"]),
            seed_entity_ids=args.get("seed_entity_ids") or [case["core_entity_id"]],
            projection_relation_types=args.get("projection_relation_types"),
            edge_statuses=args.get("edge_statuses"),
            direction=args.get("direction", "directed"),
            time_window=args.get("time_window"),
            max_hops=int(args.get("max_hops", 3)),
        )
        self.ledger.save_analysis_run(case_id, result)
        warnings = [f"graph_reliability:{result['reliability']}"] if result["reliability"] == "low" else []
        return "complete", result, warnings, case_id

    # ------------------------------------------------------------------
    # Tool 9: detect_information_gaps
    # ------------------------------------------------------------------
    def _tool_detect_information_gaps(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        runs = self.ledger.list_analysis_runs(case_id)
        latest_run = runs[-1] if runs else None
        result = detect_gaps(
            core_entity_id=args["core_entity_id"],
            entities=self.ledger.list_entities(case_id),
            events=self.ledger.list_events(case_id),
            claims=self.ledger.list_claims(case_id),
            candidate_links=self.ledger.list_candidate_links(case_id),
            sources=self.ledger.list_sources(case_id, include_text=False),
            evidence=self.ledger.list_evidence(case_id),
            latest_analysis=latest_run,
            neighborhood_depth=int(args.get("neighborhood_depth", 2)),
            gap_types=args.get("gap_types"),
            event_role_templates=args.get("event_role_templates"),
            min_gap_severity=float(args.get("min_gap_severity", 0.3)),
        )
        self.ledger.replace_open_gaps(case_id, result["gaps"])
        return "complete", result, [], case_id

    # ------------------------------------------------------------------
    # Tool 10: plan_next_round
    # ------------------------------------------------------------------
    def _tool_plan_next_round(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        plan = plan_frontier_tasks(
            case_record=case,
            core_entity_id=args["core_entity_id"],
            entities=self.ledger.list_entities(case_id),
            events=self.ledger.list_events(case_id),
            claims=self.ledger.list_claims(case_id),
            sources=self.ledger.list_sources(case_id, include_text=False),
            analysis_runs=self.ledger.list_analysis_runs(case_id),
            gaps=self.ledger.list_gaps(case_id),
            existing_tasks=self.ledger.list_frontier_tasks(case_id),
            round_metrics=self.ledger.list_round_metrics(case_id),
            analysis_run_ids=args.get("analysis_run_ids"),
            gap_ids=args.get("gap_ids"),
            max_tasks=int(args.get("max_tasks", 15)),
            round_budget=int(args.get("round_budget", 50)),
            priority_weights=args.get("priority_weights"),
            max_expansion_hops=int(args.get("max_expansion_hops", 2)),
        )
        if plan["planned_tasks"]:
            self.ledger.save_frontier_tasks(case_id, plan["planned_tasks"])
            # Advance current_round so multi-round planning progresses cleanly (ROUND-01 -> ROUND-02 -> ...)
            next_round_num = int(case.get("current_round", 0)) + 1
            if next_round_num <= int(case.get("max_rounds", 5)):
                self.ledger.set_current_round(case_id, next_round_num)
        warnings = list(plan["stopping_evaluation"]["stop_reasons"]) if plan["stopping_evaluation"]["should_stop"] else []
        return "complete", plan, warnings, case_id

    # ------------------------------------------------------------------
    # Tool 11: verify_claim
    # ------------------------------------------------------------------
    def _tool_verify_claim(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        claim = self.ledger.get_claim(case_id, args["claim_id"])
        if claim is None:
            return "error", {"error": "claim_not_found", "claim_id": args["claim_id"]}, [f"claim_not_found:{args['claim_id']}"], case_id

        result = verify_claim_evidence(
            case_id=case_id,
            claim=claim,
            entities=self.ledger.list_entities(case_id),
            events=self.ledger.list_events(case_id),
            evidence=self.ledger.list_evidence(case_id),
            sources=self.ledger.list_sources(case_id),
            verification_questions=args.get("verification_questions"),
            required_source_classes=args.get("required_source_classes"),
            allowed_source_classes=case.get("allowed_source_classes"),
            min_independent_source_families=int(args.get("min_independent_source_families", 2)),
            search_counter_evidence=bool(args.get("search_counter_evidence", True)),
            search_adapter=self.adapter,
        )
        warnings = list(result.pop("warnings", []))
        self.ledger.save_verification(
            case_id,
            {
                "verification_id": result["verification_id"],
                "claim_id": result["claim_id"],
                "recommended_status": result["recommended_status"],
                "independent_source_families": result["independent_source_families"],
                "supporting_evidence_ids": result["supporting_evidence_ids"],
                "contradicting_evidence_ids": result["contradicting_evidence_ids"],
                "can_prove": result["can_prove"],
                "cannot_prove": result["cannot_prove"],
                "details": {
                    "confidence_label": result["confidence_label"],
                    "missing_required_source_classes": result["missing_required_source_classes"],
                },
                "verified_at": result["verified_at"],
            },
        )
        return "complete", result, warnings, case_id

    # ------------------------------------------------------------------
    # Tool 12: get_case_state
    # ------------------------------------------------------------------
    def _tool_get_case_state(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        search_logs = self.ledger.list_search_logs(case_id)
        data: dict[str, Any] = {
            "case": case,
            "core_entity": self.ledger.get_entity(case_id, case["core_entity_id"]),
            "tool_budget": {
                "total": case["tool_call_budget"],
                "used": case["tool_calls_used"],
                "remaining": max(0, case["tool_call_budget"] - case["tool_calls_used"]),
                "search_queries_executed": sum(len(sl.get("queries", [])) for sl in search_logs),
                "documents_fetched": len(self.ledger.list_sources(case_id, include_text=False)),
            },
            "round_metrics": self.ledger.list_round_metrics(case_id),
            "recent_audit_events": self.ledger.list_audit(case_id, limit=20),
        }

        if args.get("include_graph_summary", True):
            claims = self.ledger.list_claims(case_id)
            by_status: dict[str, int] = {}
            for c in claims:
                st = c["claim_status"]
                by_status[st] = by_status.get(st, 0) + 1
            data["graph_summary"] = {
                "entities": len(self.ledger.list_entities(case_id)),
                "events": len(self.ledger.list_events(case_id)),
                "sources": len(self.ledger.list_sources(case_id, include_text=False)),
                "evidence": len(self.ledger.list_evidence(case_id)),
                "claims_by_status": by_status,
                "fact_graph_edges": by_status.get("verified", 0),
                "provisional_graph_edges": by_status.get("supported", 0),
                "candidate_links": len(self.ledger.list_candidate_links(case_id)),
                "analysis_runs": len(self.ledger.list_analysis_runs(case_id)),
                "snapshots": len(self.ledger.list_graph_snapshots(case_id)),
            }

        if args.get("include_frontier", True):
            tasks = self.ledger.list_frontier_tasks(case_id)
            gaps = self.ledger.list_gaps(case_id, status="open")
            data["frontier_queue"] = tasks
            data["unresolved_gaps"] = gaps
            data["stopping_evaluation"] = evaluate_stopping_conditions(
                case_record=case,
                round_metrics=data["round_metrics"],
                pending_high_priority_tasks=sum(
                    1 for t in tasks if t.get("status") == "pending" and float(t.get("priority_score", 0)) >= 0.45
                ),
            )

        if args.get("include_coverage", True):
            data["source_coverage"] = self._compute_coverage(case)

        return "complete", data, [], case_id

    # ------------------------------------------------------------------
    # Tool 13: export_intelligence_report
    # ------------------------------------------------------------------
    def _tool_export_intelligence_report(
        self, args: dict[str, Any], case: dict[str, Any]
    ) -> tuple[str, dict[str, Any], list[str], str]:
        case_id = case["case_id"]
        tasks = self.ledger.list_frontier_tasks(case_id)
        round_metrics = self.ledger.list_round_metrics(case_id)
        stopping = evaluate_stopping_conditions(
            case_record=case,
            round_metrics=round_metrics,
            pending_high_priority_tasks=sum(
                1 for t in tasks if t.get("status") == "pending" and float(t.get("priority_score", 0)) >= 0.45
            ),
        )
        data = export_report(
            format_type=args.get("format", "markdown"),
            case_record=case,
            entities=self.ledger.list_entities(case_id),
            events=self.ledger.list_events(case_id),
            claims=self.ledger.list_claims(case_id),
            candidate_links=self.ledger.list_candidate_links(case_id),
            sources=self.ledger.list_sources(case_id, include_text=False),
            evidence=self.ledger.list_evidence(case_id),
            verifications=self.ledger.list_verifications(case_id),
            analysis_runs=self.ledger.list_analysis_runs(case_id),
            gaps=self.ledger.list_gaps(case_id),
            frontier_tasks=tasks,
            coverage_summary=self._compute_coverage(case),
            stopping_evaluation=stopping,
            audit_log=self.ledger.list_audit(case_id, limit=500),
            include_candidates=bool(args.get("include_candidates", True)),
            include_full_source_list=bool(args.get("include_full_source_list", True)),
        )
        return "complete", data, [], case_id

    # ------------------------------------------------------------------
    # v0.2.0 Lifecycle, Lint, Merge, Conflict & Preset Report Helpers
    # ------------------------------------------------------------------
    def fork_case(
        self,
        src_case_id: str,
        *,
        new_case_id: str | None = None,
        new_objective: str | None = None,
        round_note: str | None = None,
    ) -> dict[str, Any]:
        """Clone an existing case ledger into a new child case without ID remapping."""
        return _fork_case(
            self.ledger,
            src_case_id,
            new_case_id=new_case_id,
            new_objective=new_objective,
            round_note=round_note,
        )

    def diff_cases(self, old_case_id: str, new_case_id: str, *, top_movers: int = 8) -> dict[str, Any]:
        """Summarize entity/source/claim deltas and centrality shifts between two cases."""
        return _diff_cases(self.ledger, old_case_id, new_case_id, top_movers=top_movers)

    def merge_entities(
        self,
        case_id: str,
        keep_id: str,
        drop_ids: list[str],
        *,
        canonical_name: str | None = None,
        short_name: str | None = None,
        display_note: str | None = None,
    ) -> dict[str, Any]:
        """Transactionally merge duplicate entity nodes into ``keep_id``."""
        return _merge_entities(
            self.ledger,
            case_id,
            keep_id,
            drop_ids,
            canonical_name=canonical_name,
            short_name=short_name,
            display_note=display_note,
        )

    def detect_conflicts(self, case_id: str) -> list[dict[str, Any]]:
        """Detect conflicting numeric values, directions, or statuses across claims."""
        return _detect_conflicts(self.ledger, case_id)

    def lint_graph(self, case_id: str) -> dict[str, Any]:
        """Run structural and data-quality lint checks on a case ledger."""
        return _lint_graph(self.ledger, case_id)

    def export_preset_report(
        self,
        case_id: str,
        *,
        preset: str = "dossier_html",
        include_candidates: bool = True,
        include_full_source_list: bool = True,
    ) -> dict[str, Any]:
        """Export an ``executive_brief`` (Markdown) or ``dossier_html`` (8-chapter HTML)."""
        case = self.ledger.get_case(case_id)
        if case is None:
            raise ValueError(f"Unknown case_id: {case_id}")
        tasks = self.ledger.list_frontier_tasks(case_id)
        round_metrics = self.ledger.list_round_metrics(case_id)
        stopping = evaluate_stopping_conditions(
            case_record=case,
            round_metrics=round_metrics,
            pending_high_priority_tasks=sum(
                1 for t in tasks if t.get("status") == "pending" and float(t.get("priority_score", 0)) >= 0.45
            ),
        )
        fmt = "html" if preset == "dossier_html" else "markdown"
        return export_report(
            format_type=fmt,
            preset=preset,
            case_record=case,
            entities=self.ledger.list_entities(case_id),
            events=self.ledger.list_events(case_id),
            claims=self.ledger.list_claims(case_id),
            candidate_links=self.ledger.list_candidate_links(case_id),
            sources=self.ledger.list_sources(case_id, include_text=False),
            evidence=self.ledger.list_evidence(case_id),
            verifications=self.ledger.list_verifications(case_id),
            analysis_runs=self.ledger.list_analysis_runs(case_id),
            gaps=self.ledger.list_gaps(case_id),
            frontier_tasks=tasks,
            coverage_summary=self._compute_coverage(case),
            stopping_evaluation=stopping,
            audit_log=self.ledger.list_audit(case_id, limit=500),
            include_candidates=include_candidates,
            include_full_source_list=include_full_source_list,
        )
