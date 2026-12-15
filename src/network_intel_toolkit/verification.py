"""Independent evidence verification, source-family clustering, and counter-evidence checks."""

from __future__ import annotations

from typing import Any

from .adapters.base import SearchAdapter, SearchRequest
from .models import (
    RELIABILITY_WEIGHTS,
    SOURCE_CLAIM_TYPE_WEIGHTS,
    new_id,
    parse_iso_date,
    utc_now_iso,
)
from .security import assign_source_family_id, extract_domain, extract_repost_attribution

_PREDICATE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ACQUIRED": ("收购", "并购", "acquire", "acquisition", "merger"),
    "SUPPLIES": ("供应", "供货", "suppl", "vendor"),
    "PURCHASES_FROM": ("采购", "买方", "purchase", "procure"),
    "OWNS": ("控股", "持股", "股权", "own", "subsidiary", "stake"),
    "DIRECTOR_OF": ("董事", "总经理", "ceo", "cto", "法定代表人", "director"),
    "INVESTED_IN": ("投资", "领投", "invest"),
    "LICENSES": ("许可", "授权", "license"),
    "COLLABORATES_WITH": ("合作", "联合研发", "collaborat", "joint development"),
    "PARTICIPATES_IN": ("参与", "承建", "中标", "项目", "participat", "award", "project"),
    "FILED_PATENT": ("专利", "patent"),
    "LITIGATES_WITH": ("起诉", "诉讼", "法院", "lawsuit", "litigat", "sued"),
}


def _quote_matches_claim_predicate(quote: str, claim: dict[str, Any], event_title: str = "") -> bool:
    q = (quote or "").lower()
    if event_title and len(event_title) >= 4 and event_title.lower() in q:
        return True
    evt_id = str(claim.get("event_id") or "")
    if evt_id and evt_id.lower() in q:
        return True
    kws = _PREDICATE_KEYWORDS.get(str(claim.get("predicate") or "").upper(), ())
    if not kws:
        return False
    return any(kw in q for kw in kws)


def _evidence_date(src: dict[str, Any]) -> str:
    return parse_iso_date(src.get("event_date")) or parse_iso_date(src.get("published_at")) or ""


def verify_claim_evidence(
    *,
    case_id: str,
    claim: dict[str, Any],
    entities: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    events: list[dict[str, Any]] | None = None,
    verification_questions: list[str] | None = None,
    required_source_classes: list[str] | None = None,
    allowed_source_classes: list[str] | None = None,
    min_independent_source_families: int = 2,
    search_counter_evidence: bool = True,
    search_adapter: SearchAdapter | None = None,
) -> dict[str, Any]:
    """Evaluate independence, reliability, entity resolution, and counter-evidence for a claim.

    Read-only with respect to the Fact Graph: returns ``recommended_claim_update`` so the
    caller commits the updated status atomically via ``commit_graph_updates``.
    """
    entity_map = {e["entity_id"]: e for e in entities}
    source_map = {s["source_id"]: s for s in sources}
    ev_map = {e["evidence_id"]: e for e in evidence}
    event_map = {ev["event_id"]: ev for ev in (events or [])}

    subj = entity_map.get(claim["subject_entity_id"])
    obj = entity_map.get(claim["object_entity_id"]) if claim.get("object_entity_id") else None
    event_obj = event_map.get(claim["event_id"]) if claim.get("event_id") else None
    event_title = str(event_obj.get("title") or "") if event_obj else ""

    supporting_ev: list[dict[str, Any]] = []
    contradicting_ev: list[dict[str, Any]] = []

    attached_ids = list(claim.get("evidence_ids") or []) + list(claim.get("counter_evidence_ids") or [])
    seen_ev: set[str] = set()
    for eid in attached_ids:
        if eid in seen_ev:
            continue
        seen_ev.add(eid)
        ev = ev_map.get(eid)
        if not ev:
            continue
        if ev.get("support_type") == "contradicts" or eid in (claim.get("counter_evidence_ids") or []):
            contradicting_ev.append(ev)
        elif ev.get("support_type") == "supports":
            supporting_ev.append(ev)

    # Scan other case evidence for contradictions ONLY when subject AND (object or event/predicate) match!
    subj_name = subj["canonical_name"] if subj else ""
    obj_name = obj["canonical_name"] if obj else ""
    if search_counter_evidence:
        for ev in evidence:
            if ev["evidence_id"] in seen_ev:
                continue
            if ev.get("support_type") != "contradicts":
                continue
            quote = ev.get("quote_or_excerpt", "")
            if not subj_name or subj_name not in quote:
                continue
            if obj_name:
                if obj_name not in quote:
                    continue
            else:
                if not _quote_matches_claim_predicate(quote, claim, event_title):
                    continue
            contradicting_ev.append(ev)
            seen_ev.add(ev["evidence_id"])

    # Cluster supporting sources into independent source families (preventing PR syndication double-counting!)
    support_families: dict[str, list[dict[str, Any]]] = {}
    clustered_sources_seen: list[dict[str, Any]] = []
    supporting_classes: set[str] = set()
    distinct_publishers: set[str] = set()
    for ev in supporting_ev:
        src = source_map.get(ev["source_id"])
        if not src:
            continue
        fam_id = src.get("source_family_id")
        if not fam_id:
            fam_id, _ = assign_source_family_id(
                url=src["url"],
                title=src.get("title") or "",
                text=src.get("text_content") or ev.get("quote_or_excerpt") or "",
                publisher=src.get("publisher"),
                existing_sources=clustered_sources_seen,
            )
        src_copy = {**src, "source_family_id": fam_id}
        clustered_sources_seen.append(src_copy)
        pub_key = (src.get("publisher") or extract_domain(src.get("url", ""))).strip().lower()
        if pub_key:
            distinct_publishers.add(pub_key)
        support_families.setdefault(fam_id, []).append(
            {
                "source_id": src["source_id"],
                "url": src["url"],
                "title": src.get("title"),
                "publisher": src.get("publisher"),
                "source_class": src.get("source_class"),
                "reliability_class": src.get("reliability_class", "unknown"),
                "published_at": src.get("published_at"),
                "event_date": src.get("event_date"),
                "evidence_id": ev["evidence_id"],
                "locator": ev["locator"],
            }
        )
        if src.get("source_class"):
            supporting_classes.add(src["source_class"])

    # Cluster contradicting sources into independent families too
    contradict_families: dict[str, list[dict[str, Any]]] = {}
    contradict_sources_seen: list[dict[str, Any]] = []
    contradict_details: list[dict[str, Any]] = []
    best_contra_weight = 0.0
    latest_contra_date = ""
    for ev in contradicting_ev:
        src = source_map.get(ev["source_id"])
        if not src:
            continue
        fam = src.get("source_family_id")
        if not fam:
            fam, _ = assign_source_family_id(
                url=src["url"],
                title=src.get("title") or "",
                text=src.get("text_content") or ev.get("quote_or_excerpt") or "",
                publisher=src.get("publisher"),
                existing_sources=contradict_sources_seen,
            )
        contradict_sources_seen.append({**src, "source_family_id": fam})
        rel_cls = src.get("reliability_class", "unknown")
        w = RELIABILITY_WEIGHTS.get(rel_cls, 0.3)
        if w > best_contra_weight:
            best_contra_weight = w
        dt = _evidence_date(src)
        if dt > latest_contra_date:
            latest_contra_date = dt
        item = {
            "source_id": src["source_id"],
            "url": src["url"],
            "source_class": src.get("source_class"),
            "reliability_class": rel_cls,
            "published_at": src.get("published_at"),
            "event_date": src.get("event_date"),
            "evidence_id": ev["evidence_id"],
            "locator": ev["locator"],
            "excerpt": ev["quote_or_excerpt"][:200],
        }
        contradict_families.setdefault(fam, []).append(item)
        contradict_details.append(item)

    # Optional active counter-evidence search via adapter (respecting allowed_source_classes!)
    counter_hits: list[dict[str, Any]] = []
    warnings: list[str] = []
    if search_counter_evidence and search_adapter is not None and subj_name:
        default_counter_classes = ["filing", "official_registry", "news", "court_public"]
        if allowed_source_classes:
            allowed_set = set(allowed_source_classes)
            search_classes = [sc for sc in default_counter_classes if sc in allowed_set]
        else:
            search_classes = default_counter_classes
        if search_classes:
            target_phrase = f"{subj_name} {obj_name or event_title}".strip()
            req = SearchRequest(
                query=f"{target_phrase} 否认 澄清 终止 取消 denied terminated",
                source_classes=search_classes,
                max_results=5,
            )
            hits, w = search_adapter.search(req)
            warnings.extend(w)
            counter_hits = [h.to_dict() for h in hits]

    # Check required source classes & entity resolution
    missing_req_classes = [sc for sc in (required_source_classes or []) if sc not in supporting_classes]
    identity_unresolved = bool(
        (subj and subj.get("resolution_status") == "unresolved")
        or (obj and obj.get("resolution_status") == "unresolved")
    )

    # Also detect cross-domain repost attribution ("来源：XX") so syndicated wires aren't over-counted.
    upstream_attributions: set[str] = set()
    for items in support_families.values():
        for item in items:
            src_obj = source_map.get(item["source_id"], {})
            attr = extract_repost_attribution(src_obj.get("text_content") or "")
            if attr:
                upstream_attributions.add(attr)
    if upstream_attributions and len(support_families) >= 2:
        warnings.append(
            f"repost_attribution_detected: upstream={sorted(upstream_attributions)}"
        )

    # Inform callers when entity resolution is the only gate holding back verification.
    if identity_unresolved and len(support_families) >= min_independent_source_families and not contradicting_ev:
        warnings.append("ready_with_entity_resolution: corroborate entity identity to unlock verified status")

    # Factor in claim-level source_claim_type (e.g. audited/filing vs estimate/media_secondary).
    claim_type_key = str(claim.get("source_claim_type") or "unknown").lower()
    claim_type_weight = SOURCE_CLAIM_TYPE_WEIGHTS.get(claim_type_key, 0.50)

    best_reliability = max(
        (
            RELIABILITY_WEIGHTS.get(item["reliability_class"], 0.3)
            for items in support_families.values()
            for item in items
        ),
        default=0.0,
    )
    support_weight_sum = sum(
        max(RELIABILITY_WEIGHTS.get(item["reliability_class"], 0.3) for item in items)
        for items in support_families.values()
    )
    contra_weight_sum = sum(
        max(RELIABILITY_WEIGHTS.get(item["reliability_class"], 0.3) for item in items)
        for items in contradict_families.values()
    )
    latest_support_date = max(
        (
            (parse_iso_date(item.get("event_date")) or parse_iso_date(item.get("published_at")) or "")
            for items in support_families.values()
            for item in items
        ),
        default="",
    )

    # Warn if multiple source families actually come from a single publisher/domain
    fam_count = len(support_families)
    same_publisher_warning = fam_count >= 2 and len(distinct_publishers) < min_independent_source_families
    if same_publisher_warning:
        warnings.append(
            f"multiple_families_share_same_publisher: families={fam_count}, distinct_publishers={len(distinct_publishers)}"
        )
    if claim_type_key == "estimate":
        warnings.append("claim_is_estimate: numeric estimate should not be cited as audited fact")

    # Determine whether contradiction outweighs/invalidates current support
    contra_overrides_support = False
    if contradicting_ev:
        if fam_count == 0:
            contra_overrides_support = True
        elif best_contra_weight >= 0.75 and (
            best_contra_weight > best_reliability
            or (latest_contra_date and latest_support_date and latest_contra_date >= latest_support_date)
            or contra_weight_sum >= support_weight_sum
        ):
            contra_overrides_support = True
        else:
            warnings.append(
                "contradiction_present_but_outweighed_by_newer_or_stronger_support"
            )

    # Determine recommended status (fam_count == 0 BEFORE valid_to check!)
    if contra_overrides_support:
        rec_status = "contradicted"
        confidence_label = "contradicted_by_evidence"
    elif identity_unresolved:
        rec_status = "unresolved"
        confidence_label = "blocked_by_entity_ambiguity"
    elif fam_count == 0:
        rec_status = "unresolved"
        confidence_label = "insufficient_evidence"
    elif claim.get("valid_to"):
        rec_status = "historical"
        confidence_label = "ended_or_historical"
    elif (
        fam_count >= min_independent_source_families
        and not missing_req_classes
        and best_reliability >= 0.7
        and not same_publisher_warning
        and not contradicting_ev
    ):
        rec_status = "verified"
        confidence_label = "high_independent_evidence"
    elif contradicting_ev:
        rec_status = "supported"
        confidence_label = "disputed_requires_manual_review"
    else:
        rec_status = "supported"
        confidence_label = "needs_independent_corroboration"

    # Build explicit can_prove / cannot_prove statements and independent limitations
    rel_classes_list = sorted(
        {item["reliability_class"] for items in support_families.values() for item in items}
    )
    if rec_status == "contradicted":
        can_prove = f"存在来自 {len(contradict_families)} 个来源家族的反证或官方澄清，否定或削弱了 {claim['predicate']} 主张。"
        cannot_prove = "不能据此将该关系作为当前有效事实写入 Fact Graph。"
    elif rec_status == "verified":
        can_prove = (
            f"在 {fam_count} 个独立来源家族（{len(distinct_publishers)} 个独立发布方，可靠度类别：{', '.join(rel_classes_list)}）"
            f"中均有可定位原文证据支持 {claim['predicate']} 关系。"
        )
        cannot_prove = "不能证明超出引文范围的未披露交易细节、未来履约结果或全部关联网络。"
    elif rec_status == "historical":
        can_prove = f"已有 {fam_count} 个独立来源家族记录该关系在历史有效期（截止 {claim.get('valid_to')}）内的存在。"
        cannot_prove = "不能证明该关系在截止日期之后仍然有效。"
    elif rec_status == "unresolved":
        can_prove = "目前尚无足够且无歧义的证据支持该主张。"
        cannot_prove = "不能据此将该关系视作已证实或初步支持事实。"
    else:
        can_prove = f"现有 {fam_count} 个独立来源家族提供了初步支持线索。"
        cannot_prove = (
            f"尚不足以达到 verified 标准（需要 >= {min_independent_source_families} 个独立来源家族/发布方且满足来源类别要求）。"
        )

    limitations: list[str] = [cannot_prove]
    if claim.get("predicate") == "PARTICIPATES_IN":
        limitations.append("共同参与同一事件不能直接推导两个参与主体之间存在直接商业合作或合同关系。")
    if rel_classes_list == ["company_primary"]:
        limitations.append("单一企业宣传/自述材料不能单独证明独立第三方核验后的履约或经营成果。")
    if same_publisher_warning:
        limitations.append("多个来源家族归属同一发布方/域名，实际独立交叉核验力度不足。")

    # Keep supporting evidence_ids cleanly separated from contradicting evidence_ids (never emit "MISSING"!)
    contra_ev_id_set = {e["evidence_id"] for e in contradicting_ev}
    clean_support_ids = list(
        dict.fromkeys(
            eid for eid in claim.get("evidence_ids", []) if eid not in contra_ev_id_set
        )
    )
    if not clean_support_ids and supporting_ev:
        clean_support_ids = [ev["evidence_id"] for ev in supporting_ev]

    ver_id = new_id("VER")
    result = {
        "verification_id": ver_id,
        "claim_id": claim["claim_id"],
        "previous_status": claim["claim_status"],
        "recommended_status": rec_status,
        "confidence_label": confidence_label,
        "source_claim_type": claim_type_key,
        "source_claim_type_weight": claim_type_weight,
        "upstream_attributions": sorted(upstream_attributions),
        "independent_source_families": sorted(support_families.keys()),
        "independent_source_family_count": fam_count,
        "distinct_publishers": sorted(distinct_publishers),
        "distinct_publisher_count": len(distinct_publishers),
        "min_independent_source_families": min_independent_source_families,
        "supporting_sources_by_family": support_families,
        "supporting_evidence_ids": [ev["evidence_id"] for ev in supporting_ev],
        "contradicting_evidence_ids": [ev["evidence_id"] for ev in contradicting_ev],
        "contradicting_source_family_count": len(contradict_families),
        "contradictions": contradict_details,
        "counter_evidence_search_hits": counter_hits,
        "missing_required_source_classes": missing_req_classes,
        "identity_unresolved": identity_unresolved,
        "verification_questions": verification_questions or [],
        "can_prove": can_prove,
        "cannot_prove": cannot_prove,
        "recommended_claim_update": {
            "claim_id": claim["claim_id"],
            "subject_entity_id": claim["subject_entity_id"],
            "predicate": claim["predicate"],
            "object_entity_id": claim.get("object_entity_id"),
            "event_id": claim.get("event_id"),
            "role": claim.get("role"),
            "claim_status": rec_status,
            "evidence_ids": clean_support_ids,
            "valid_from": claim.get("valid_from"),
            "valid_to": claim.get("valid_to"),
            "event_date": claim.get("event_date"),
            "published_at": claim.get("published_at"),
            "independent_source_families": sorted(support_families.keys()),
            "counter_evidence_ids": [e["evidence_id"] for e in contradicting_ev],
            "confidence_label": confidence_label,
            "limitations": limitations,
            "numeric_value": claim.get("numeric_value"),
            "unit": claim.get("unit"),
            "currency": claim.get("currency"),
            "direction_note": claim.get("direction_note"),
            "source_claim_type": claim.get("source_claim_type"),
            "notes": claim.get("notes"),
        },
        "verified_at": utc_now_iso(),
        "warnings": warnings,
    }
    return result
