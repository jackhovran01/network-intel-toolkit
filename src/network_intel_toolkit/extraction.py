"""Evidence-grounded deterministic extractor for entities, events, claims, dates, identifiers, and tables."""

from __future__ import annotations

import re
from typing import Any

from .models import (
    new_id,
    normalize_name,
    parse_iso_date,
    sha256_text,
)
from .security import detect_prompt_injection_signals

# Identifier regexes (ASCII boundaries so CJK-adjacent tokens still match accurately)
USCC_RE = re.compile(r"(?<![A-Za-z0-9])[0-9A-HJ-NPQRTUWXY]{2}\d{6}[0-9A-HJ-NPQRTUWXY]{10}(?![A-Za-z0-9])")
LEI_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z0-9]{18}\d{2}(?![A-Za-z0-9])")
PATENT_RE = re.compile(r"(?<![A-Za-z0-9])(?:CN|US|EP|WO|JP|KR)\s?\d{4,12}[A-Z]\d?(?![A-Za-z0-9])")
DOMAIN_RE = re.compile(r"(?<![A-Za-z0-9])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:com|cn|org|net|io|ai|gov|edu|example)(?![A-Za-z0-9])", re.I)

# Date regexes
ISO_DATE_RE = re.compile(r"\b(20\d{2}|19\d{2})[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|[12]\d|3[01])\b")
ZH_DATE_RE = re.compile(r"(20\d{2}|19\d{2})年(0?[1-9]|1[0-2])月(0?[1-9]|[12]\d|3[01])日")
EN_DATE_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s+(20\d{2}|19\d{2})\b",
    re.I,
)
_EN_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}

# Candidate entity suffixes (ZH + EN)
ZH_COMPANY_RE = re.compile(
    r"([\u4e00-\u9fffA-Za-z0-9]{2,18}(?:股份有限公司|有限责任公司|新能源科技有限公司|科技有限公司|精密制造有限公司|精密有限公司|集团有限公司|有限公司|集团|公司))"
)
EN_COMPANY_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&\-]+(?:\s+[A-Z][A-Za-z0-9&\-]+){0,4}\s+(?:Inc\.|Corp\.|Corporation|Ltd\.|Limited|LLC|GmbH|Co\.,?\s*Ltd\.?))"
)
PROJECT_RE = re.compile(
    r"((?:20\d{2}\s*)?[\u4e00-\u9fffA-Za-z0-9]{2,20}(?:项目|工程|产线项目|招标项目|采购项目))"
)

# Relation & contradiction patterns (conservative: always emit candidate/contradicted, never verified)
RELATION_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("ACQUIRED", re.compile(r"(收购了|并购了|完成收购|收购|并购|acquired|has acquired)", re.I), "supports"),
    ("SUPPLIES", re.compile(r"(向.+?供应|供应给|是.+?的供应商|中标.+?供应|supplies to|supplier to|supplies)", re.I), "supports"),
    ("PURCHASES_FROM", re.compile(r"(从.+?采购|向.+?采购|purchases from|procured from)", re.I), "supports"),
    ("OWNS", re.compile(r"(控股|全资持股|持有.+?股份|owns|subsidiary of|majority stake)", re.I), "supports"),
    ("DIRECTOR_OF", re.compile(r"(担任.+?(?:董事|总经理|CEO|法定代表人|CTO|总裁)|director of|chief executive officer of)", re.I), "supports"),
    ("INVESTED_IN", re.compile(r"(投资了|领投|战略投资|invested in)", re.I), "supports"),
    ("LICENSES", re.compile(r"(授权许可|技术许可|许可给|licensed to|licenses)", re.I), "supports"),
    ("COLLABORATES_WITH", re.compile(r"(签署战略合作|达成合作|联合研发|合作协议|collaborates with|joint development agreement)", re.I), "supports"),
    ("PARTICIPATES_IN", re.compile(r"(参与了|参与|承建|中标|中选|担任.*?(?:业主|总包|承包方|供应商|审批方|合作方)|participates in|awarded|contractor for)", re.I), "supports"),
    ("FILED_PATENT", re.compile(r"(申请专利|专利申请号|申请人[：:]|filed patent)", re.I), "supports"),
    ("LITIGATES_WITH", re.compile(r"(起诉|诉讼|诉至法院|lawsuit against|sued)", re.I), "supports"),
]

CONTRADICTION_RE = re.compile(
    r"(否认|澄清|未达成|终止收购|终止谈判|取消交易|并未|不实|谣言|虚假消息|撤回|失效|已终止|"
    r"denies|denied|terminated|called off|did not acquire|no agreement|retracted|false report)",
    re.I,
)

EVENT_TYPE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("procurement", re.compile(r"(采购|招标|中标|投标|procurement|tender|rfp|award notice)", re.I)),
    ("m_and_a", re.compile(r"(并购|收购|merger|acquisition)", re.I)),
    ("patent", re.compile(r"(专利|patent|发明申请)", re.I)),
    ("licensing", re.compile(r"(技术许可|授权许可|license agreement|licensing)", re.I)),
    ("lawsuit", re.compile(r"(诉讼|起诉|判决|court filing|lawsuit|litigation)", re.I)),
    ("regulatory", re.compile(r"(行政许可|监管|备案|审批|penalty|approval|filing)", re.I)),
    ("partnership", re.compile(r"(战略合作|合作签约|partnership|mou|joint venture)", re.I)),
    ("project", re.compile(r"(项目|产线|工程|project|facility)", re.I)),
]


def _extract_dates(text: str) -> list[str]:
    found: list[str] = []
    for y, m, d in ISO_DATE_RE.findall(text):
        found.append(f"{int(y):04d}-{int(m):02d}-{int(d):02d}")
    for y, m, d in ZH_DATE_RE.findall(text):
        found.append(f"{int(y):04d}-{int(m):02d}-{int(d):02d}")
    for month_name, d, y in EN_DATE_RE.findall(text):
        m = _EN_MONTHS.get(month_name.lower())
        if m:
            found.append(f"{int(y):04d}-{m:02d}-{int(d):02d}")
    return list(dict.fromkeys(found))


def _extract_identifiers(text: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for match in USCC_RE.findall(text):
        key = ("USCC", match)
        if key not in seen:
            seen.add(key)
            items.append({"type": "USCC", "value": match, "jurisdiction": "CN"})
    for match in PATENT_RE.findall(text):
        cleaned = re.sub(r"\s+", "", match)
        jur = cleaned[:2]
        key = ("PATENT", cleaned)
        if key not in seen:
            seen.add(key)
            items.append({"type": "PATENT", "value": cleaned, "jurisdiction": jur})
    for match in LEI_RE.findall(text):
        # Avoid double-counting USCC (18 chars) or patent numbers.
        if USCC_RE.fullmatch(match) or len(match) != 20:
            continue
        key = ("LEI", match)
        if key not in seen:
            seen.add(key)
            items.append({"type": "LEI", "value": match, "jurisdiction": "GLOBAL"})
    for match in DOMAIN_RE.findall(text):
        val = match.lower()
        key = ("DOMAIN", val)
        if key not in seen:
            seen.add(key)
            items.append({"type": "DOMAIN", "value": val, "jurisdiction": "GLOBAL"})
    return items


def _find_mentioned_entities(
    text: str, known_entities: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for ent in known_entities:
        names = [ent["canonical_name"], *ent.get("aliases", [])]
        for nm in names:
            if nm and len(nm.strip()) >= 2 and nm.lower() in text.lower():
                if ent["entity_id"] not in seen_ids:
                    seen_ids.add(ent["entity_id"])
                    hits.append(ent)
                break
    return hits


def _detect_event_type(text: str) -> str | None:
    for evt_type, pat in EVENT_TYPE_PATTERNS:
        if pat.search(text):
            return evt_type
    return None


def _extract_role_hint(text: str, entity_name: str) -> str | None:
    # Look for "业主：XXX", "总包：XXX", "供应商：XXX", "审批方：XXX", etc.
    role_map = [
        ("owner", ("业主", "建设方", "项目方", "owner")),
        ("buyer", ("采购方", "买方", "招标人", "buyer")),
        ("supplier", ("供应商", "供货方", "supplier")),
        ("contractor", ("总包", "承包方", "承建方", "contractor")),
        ("approver", ("审批方", "批准方", "approver")),
        ("regulator", ("监管", "备案机构", "regulator")),
        ("partner", ("合作方", "联合体", "partner")),
        ("applicant", ("申请人", "applicant")),
        ("inventor", ("发明人", "inventor")),
    ]
    for role, kws in role_map:
        for kw in kws:
            if re.search(rf"{re.escape(kw)}\s*[：:为是]?\s*{re.escape(entity_name)}", text, re.I):
                return role
            if re.search(rf"{re.escape(entity_name)}.{{0,8}}(?:作为|担任|为)\s*{re.escape(kw)}", text, re.I):
                return role
    return None


def extract_from_source(
    *,
    source: dict[str, Any],
    extract_types: list[str],
    known_entities: list[dict[str, Any]],
    focus_entity_ids: list[str] | None = None,
    language: str | None = None,
    extraction_agent: str = "evidence-agent",
) -> dict[str, Any]:
    """Run rule-based evidence extraction over a fetched source's locatable segments.

    Every extracted entity mention, event, identifier, date, and candidate claim cites
    a concrete ``evidence_id`` pointing back to an exact quote and locator.
    """
    types_set = set(extract_types)
    source_id = source["source_id"]
    segments = source.get("segments") or []
    if not segments and source.get("text_content"):
        segments = [{"locator": "p:1", "kind": "p", "text": source["text_content"]}]
    tables = source.get("tables") or []

    evidence_records: list[dict[str, Any]] = []
    entity_candidates: list[dict[str, Any]] = []
    event_candidates: list[dict[str, Any]] = []
    claim_candidates: list[dict[str, Any]] = []
    dates_found: list[dict[str, Any]] = []
    identifiers_found: list[dict[str, Any]] = []
    warnings: list[str] = []

    seen_entities: set[str] = set()
    seen_events: set[str] = set()
    seen_claims: set[str] = set()

    focus_set = set(focus_entity_ids or [])

    def add_evidence(quote: str, locator: str, support_type: str = "supports", meta: dict[str, Any] | None = None) -> str:
        excerpt = quote.strip()
        if len(excerpt) > 600:
            excerpt = excerpt[:600] + "..."
        evi_hash = sha256_text(f"{source_id}|{locator}|{excerpt}")
        ev_id = new_id("EVI", evi_hash)
        if not any(e["evidence_id"] == ev_id for e in evidence_records):
            evidence_records.append(
                {
                    "evidence_id": ev_id,
                    "source_id": source_id,
                    "quote_or_excerpt": excerpt,
                    "locator": locator,
                    "support_type": support_type,
                    "extraction_method": "rule_based_v1",
                    "extraction_agent": extraction_agent,
                    "content_hash": evi_hash,
                    "metadata": meta or {},
                }
            )
        return ev_id

    # If the source carries structured metadata hints (e.g., authorized filing metadata),
    # record them separately without fabricating quotes.
    for seg in segments:
        locator = str(seg.get("locator") or "p:1")
        text = str(seg.get("text") or "").strip()
        if not text:
            continue

        # Flag untrusted prompt-injection text inside source content!
        injections = detect_prompt_injection_signals(text)
        if injections:
            warnings.append(f"untrusted_instruction_pattern_ignored@{locator}: {injections[0]}")
            # Do NOT treat prompt-injection lines as evidence/claims.
            continue

        seg_dates = _extract_dates(text)
        seg_ids = _extract_identifiers(text)
        is_contradiction = bool(CONTRADICTION_RE.search(text))
        support_type = "contradicts" if is_contradiction else "supports"

        if "dates" in types_set and seg_dates:
            ev_id = add_evidence(text, locator, "context_only")
            for dt in seg_dates:
                dates_found.append({"date": dt, "locator": locator, "evidence_id": ev_id})

        if "identifiers" in types_set and seg_ids:
            ev_id = add_evidence(text, locator, "context_only")
            for ident in seg_ids:
                identifiers_found.append({**ident, "locator": locator, "evidence_id": ev_id})

        # Discover candidate entities
        if "entities" in types_set or "relationships" in types_set or "claims" in types_set:
            discovered_names: list[tuple[str, str]] = []
            for m in ZH_COMPANY_RE.findall(text):
                discovered_names.append((m.strip(), "company"))
            for m in EN_COMPANY_RE.findall(text):
                discovered_names.append((m.strip(), "company"))
            for m in PROJECT_RE.findall(text):
                discovered_names.append((m.strip(), "project"))
            # Known entities appearing verbatim
            known_hits = _find_mentioned_entities(text, known_entities)
            for ke in known_hits:
                discovered_names.append((ke["canonical_name"], ke["entity_type"]))

            for name, etype in discovered_names:
                norm = normalize_name(name)
                if not norm or len(norm) < 2:
                    continue
                if norm not in seen_entities:
                    seen_entities.add(norm)
                    ev_id = add_evidence(text, locator, "context_only")
                    # Attach identifiers only when single company dominates the segment.
                    attached_ids = seg_ids if len(discovered_names) == 1 else []
                    entity_candidates.append(
                        {
                            "mention_id": new_id("MNT", f"{source_id}:{norm}"),
                            "name": name,
                            "entity_type": etype,
                            "context": text[:200],
                            "identifiers": attached_ids,
                            "evidence_id": ev_id,
                            "locator": locator,
                        }
                    )

        # Discover events
        evt_type = _detect_event_type(text)
        seg_event_id: str | None = None
        if evt_type and ("events" in types_set or "claims" in types_set or "relationships" in types_set):
            proj_matches = PROJECT_RE.findall(text)
            evt_title = proj_matches[0].strip() if proj_matches else (source.get("title") or f"{evt_type} event")
            norm_evt = f"{evt_type}:{normalize_name(evt_title)}"
            seg_event_id = new_id("EVT", norm_evt)
            if norm_evt not in seen_events:
                seen_events.add(norm_evt)
                ev_id = add_evidence(text, locator, "context_only")
                event_candidates.append(
                    {
                        "event_id": seg_event_id,
                        "event_type": evt_type,
                        "title": evt_title,
                        "event_date": seg_dates[0] if seg_dates else parse_iso_date(source.get("event_date")),
                        "description": text[:280],
                        "evidence_ids": [ev_id],
                    }
                )

        # Discover candidate relationships & claims between known entities (or focus entities)
        if "relationships" in types_set or "claims" in types_set:
            known_hits = _find_mentioned_entities(text, known_entities)
            if focus_set:
                relevant = any(e["entity_id"] in focus_set for e in known_hits)
                if not relevant and known_hits:
                    pass
            # Match direct predicates only when explicit textual cues exist.
            for predicate, pat, default_support in RELATION_PATTERNS:
                if not pat.search(text):
                    continue
                ev_support = "contradicts" if is_contradiction else default_support
                if predicate == "PARTICIPATES_IN" and seg_event_id and known_hits:
                    ev_id = add_evidence(text, locator, ev_support)
                    for ent in known_hits:
                        key = f"{ent['entity_id']}|{predicate}|{seg_event_id}|{ev_support}"
                        if key in seen_claims:
                            continue
                        seen_claims.add(key)
                        role = _extract_role_hint(text, ent["canonical_name"])
                        claim_candidates.append(
                            {
                                "claim_id": new_id("CLM", f"{source_id}:{key}"),
                                "subject_entity_id": ent["entity_id"],
                                "predicate": predicate,
                                "object_entity_id": None,
                                "event_id": seg_event_id,
                                "role": role,
                                "claim_status": "contradicted" if is_contradiction else "candidate",
                                "evidence_ids": [ev_id],
                                "event_date": seg_dates[0] if seg_dates else parse_iso_date(source.get("event_date")),
                                "published_at": parse_iso_date(source.get("published_at")),
                                "independent_source_families": (
                                    [source["source_family_id"]] if source.get("source_family_id") else []
                                ),
                                "counter_evidence_ids": [ev_id] if is_contradiction else [],
                                "limitations": [
                                    "Extracted by deterministic rule matcher; requires verification before Fact Graph promotion."
                                ],
                            }
                        )
                elif len(known_hits) >= 2:
                    subj, obj = known_hits[0], known_hits[1]
                    key = f"{subj['entity_id']}|{predicate}|{obj['entity_id']}|{ev_support}"
                    if key in seen_claims:
                        continue
                    seen_claims.add(key)
                    ev_id = add_evidence(text, locator, ev_support)
                    claim_candidates.append(
                        {
                            "claim_id": new_id("CLM", f"{source_id}:{key}"),
                            "subject_entity_id": subj["entity_id"],
                            "predicate": predicate,
                            "object_entity_id": obj["entity_id"],
                            "event_id": seg_event_id,
                            "claim_status": "contradicted" if is_contradiction else "candidate",
                            "evidence_ids": [ev_id],
                            "event_date": seg_dates[0] if seg_dates else parse_iso_date(source.get("event_date")),
                            "published_at": parse_iso_date(source.get("published_at")),
                            "independent_source_families": (
                                [source["source_family_id"]] if source.get("source_family_id") else []
                            ),
                            "counter_evidence_ids": [ev_id] if is_contradiction else [],
                            "limitations": [
                                "Extracted by deterministic rule matcher; co-occurrence alone never promotes to Fact Graph."
                            ],
                        }
                    )

    result_tables = tables if "tables" in types_set else []
    return {
        "source_id": source_id,
        "language": language or source.get("language") or "und",
        "evidence_records": evidence_records,
        "entities": entity_candidates if "entities" in types_set else [],
        "events": event_candidates if "events" in types_set else [],
        "relationships": claim_candidates if "relationships" in types_set else [],
        "claims": claim_candidates if "claims" in types_set else [],
        "dates": dates_found if "dates" in types_set else [],
        "identifiers": identifiers_found if "identifiers" in types_set else [],
        "tables": result_tables,
        "warnings": warnings,
    }
