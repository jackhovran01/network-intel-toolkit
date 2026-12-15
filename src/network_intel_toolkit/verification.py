"""Independent evidence verification, source-family clustering, and counter-evidence checks."""

from __future__ import annotations

from typing import Any

from .adapters.base import SearchAdapter, SearchRequest
from .models import RELIABILITY_WEIGHTS, new_id, utc_now_iso
from .security import assign_source_family_id


def verify_claim_evidence(
    *,
    case_id: str,
    claim: dict[str, Any],
    entities: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    verification_questions: list[str] | None = None,
    required_source_classes: list[str] | None = None,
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

    subj = entity_map.get(claim["subject_entity_id"])
    obj = entity_map.get(claim["object_entity_id"]) if claim.get("object_entity_id") else None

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

    # Also scan ALL other evidence in the case mentioning the same subject/object for contradictions!
    subj_name = subj["canonical_name"] if subj else ""
    obj_name = obj["canonical_name"] if obj else ""
    if search_counter_evidence:
        for ev in evidence:
            if ev["evidence_id"] in seen_ev:
                continue
            if ev.get("support_type") == "contradicts":
                quote = ev.get("quote_or_excerpt", "")
                if subj_name and subj_name in quote and (not obj_name or obj_name in quote):
                    contradicting_ev.append(ev)
                    seen_ev.add(ev["evidence_id"])

    # Cluster supporting sources into independent source families (preventing PR syndication double-counting!)
    support_families: dict[str, list[dict[str, Any]]] = {}
    clustered_sources_seen: list[dict[str, Any]] = []
    supporting_classes: set[str] = set()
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
        support_families.setdefault(fam_id, []).append(
            {
                "source_id": src["source_id"],
                "url": src["url"],
                "title": src.get("title"),
                "source_class": src.get("source_class"),
                "reliability_class": src.get("reliability_class", "unknown"),
                "published_at": src.get("published_at"),
                "evidence_id": ev["evidence_id"],
                "locator": ev["locator"],
            }
        )
        if src.get("source_class"):
            supporting_classes.add(src["source_class"])

    contradict_families: set[str] = set()
    contradict_details: list[dict[str, Any]] = []
    strong_contradiction = False
    for ev in contradicting_ev:
        src = source_map.get(ev["source_id"])
        if not src:
            continue
        fam = src.get("source_family_id") or src["source_id"]
        contradict_families.add(fam)
        rel_cls = src.get("reliability_class", "unknown")
        if RELIABILITY_WEIGHTS.get(rel_cls, 0.3) >= 0.75:
            strong_contradiction = True
        contradict_details.append(
            {
                "source_id": src["source_id"],
                "url": src["url"],
                "source_class": src.get("source_class"),
                "reliability_class": rel_cls,
                "evidence_id": ev["evidence_id"],
                "locator": ev["locator"],
                "excerpt": ev["quote_or_excerpt"][:200],
            }
        )

    # Optional active counter-evidence search via adapter
    counter_hits: list[dict[str, Any]] = []
    warnings: list[str] = []
    if search_counter_evidence and search_adapter is not None and subj_name:
        target_phrase = f"{subj_name} {obj_name}".strip()
        req = SearchRequest(
            query=f"{target_phrase} 否认 澄清 终止 取消 denied terminated",
            source_classes=["filing", "official_registry", "news", "court_public"],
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

    best_reliability = max(
        (
            RELIABILITY_WEIGHTS.get(item["reliability_class"], 0.3)
            for items in support_families.values()
            for item in items
        ),
        default=0.0,
    )
    has_official_primary = any(
        item["reliability_class"] == "official_primary"
        for items in support_families.values()
        for item in items
    )

    # Determine recommended status
    fam_count = len(support_families)
    if strong_contradiction or (contradicting_ev and fam_count == 0):
        rec_status = "contradicted"
        confidence_label = "contradicted_by_evidence"
    elif identity_unresolved:
        rec_status = "unresolved"
        confidence_label = "blocked_by_entity_ambiguity"
    elif claim.get("valid_to"):
        rec_status = "historical"
        confidence_label = "ended_or_historical"
    elif fam_count == 0:
        rec_status = "unresolved"
        confidence_label = "insufficient_evidence"
    elif (fam_count >= min_independent_source_families or (has_official_primary and fam_count >= 1 and min_independent_source_families <= 1)) and not missing_req_classes and best_reliability >= 0.7:
        rec_status = "verified"
        confidence_label = "high_independent_evidence"
    elif has_official_primary and fam_count >= 2 and not missing_req_classes:
        rec_status = "verified"
        confidence_label = "official_primary_corroborated"
    else:
        rec_status = "supported"
        confidence_label = "needs_independent_corroboration"

    # Build explicit can_prove / cannot_prove statements (README Section 8)
    rel_classes_list = sorted(
        {item["reliability_class"] for items in support_families.values() for item in items}
    )
    if rec_status == "contradicted":
        can_prove = f"存在来自 {len(contradict_families)} 个来源家族的反证或官方澄清，否定或削弱了 {claim['predicate']} 主张。"
        cannot_prove = "不能据此将该关系作为当前有效事实写入 Fact Graph。"
    elif rec_status == "verified":
        can_prove = (
            f"在 {fam_count} 个独立来源家族（可靠度类别：{', '.join(rel_classes_list)}）"
            f"中均有可定位原文证据支持 {claim['predicate']} 关系。"
        )
        cannot_prove = "不能证明超出引文范围的未披露交易细节、未来履约结果或全部关联网络。"
    elif rel_classes_list == ["company_primary"]:
        can_prove = "可证明相关企业曾作出该项公开陈述或公告。"
        cannot_prove = "单一企业宣传/自述材料不能单独证明独立第三方核验后的履约或经营成果。"
    elif claim.get("predicate") == "PARTICIPATES_IN":
        can_prove = "可证明主体作为特定角色参与了该公开事件/项目。"
        cannot_prove = "共同参与同一事件不能直接推导两个参与主体之间存在直接商业合作或合同关系。"
    else:
        can_prove = f"现有 {fam_count} 个独立来源家族提供了初步支持线索。"
        cannot_prove = (
            f"尚不足以达到 verified 标准（需要 >= {min_independent_source_families} 个独立来源家族且满足来源类别要求）。"
        )

    ver_id = new_id("VER")
    result = {
        "verification_id": ver_id,
        "claim_id": claim["claim_id"],
        "previous_status": claim["claim_status"],
        "recommended_status": rec_status,
        "confidence_label": confidence_label,
        "independent_source_families": sorted(support_families.keys()),
        "independent_source_family_count": fam_count,
        "min_independent_source_families": min_independent_source_families,
        "supporting_sources_by_family": support_families,
        "supporting_evidence_ids": [ev["evidence_id"] for ev in supporting_ev],
        "contradicting_evidence_ids": [ev["evidence_id"] for ev in contradicting_ev],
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
            "evidence_ids": list(dict.fromkeys([*claim.get("evidence_ids", []), *(e["evidence_id"] for e in contradicting_ev)])) or ["MISSING"],
            "valid_from": claim.get("valid_from"),
            "valid_to": claim.get("valid_to"),
            "event_date": claim.get("event_date"),
            "published_at": claim.get("published_at"),
            "independent_source_families": sorted(support_families.keys()),
            "counter_evidence_ids": [e["evidence_id"] for e in contradicting_ev],
            "confidence_label": confidence_label,
            "limitations": [cannot_prove],
        },
        "verified_at": utc_now_iso(),
        "warnings": warnings,
    }
    return result
