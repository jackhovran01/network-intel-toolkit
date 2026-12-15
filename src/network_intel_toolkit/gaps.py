"""Five-class information gap detection aligned with README Section 5 (Round 4)."""

from __future__ import annotations

from typing import Any

from .graph_engine import expand_neighborhood
from .models import DEFAULT_EVENT_ROLE_TEMPLATES, GAP_TYPES, new_id


def detect_gaps(
    *,
    core_entity_id: str,
    entities: list[dict[str, Any]],
    events: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    candidate_links: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    latest_analysis: dict[str, Any] | None = None,
    neighborhood_depth: int = 2,
    gap_types: list[str] | None = None,
    event_role_templates: list[str] | None = None,
    min_gap_severity: float = 0.3,
) -> dict[str, Any]:
    """Detect missing entities, edges, roles, times, and evidence in the collected dataset."""
    active_types = set(gap_types or GAP_TYPES) & GAP_TYPES
    source_map = {s["source_id"]: s for s in sources}
    evidence_map = {e["evidence_id"]: e for e in evidence}
    entity_map = {e["entity_id"]: e for e in entities}

    # Include verified + supported + historical edges when inspecting neighborhood coverage.
    nbhd = expand_neighborhood(
        entities=entities,
        events=events,
        claims=claims,
        seed_entity_ids=[core_entity_id],
        max_hops=neighborhood_depth,
        claim_statuses=["verified", "supported", "historical", "unresolved", "contradicted"],
    )
    scoped_node_ids = {n["id"] for n in nbhd["nodes"]} | {core_entity_id}

    gaps: list[dict[str, Any]] = []

    def add_gap(
        gap_type: str,
        severity: float,
        description: str,
        *,
        target_entity_ids: list[str] | None = None,
        target_event_id: str | None = None,
        target_claim_id: str | None = None,
        details: dict[str, Any] | None = None,
        seed_key: str,
    ) -> None:
        if gap_type not in active_types:
            return
        sev = round(max(0.0, min(1.0, severity)), 3)
        if sev < min_gap_severity:
            return
        gaps.append(
            {
                "gap_id": new_id("GAP", f"{gap_type}:{seed_key}"),
                "gap_type": gap_type,
                "severity": sev,
                "description": description,
                "target_entity_ids": target_entity_ids or [],
                "target_event_id": target_event_id,
                "target_claim_id": target_claim_id,
                "details": details or {},
                "status": "open",
            }
        )

    # 1. missing_entity: unresolved entities or companies missing strong identifiers
    if "missing_entity" in active_types:
        for ent in entities:
            eid = ent["entity_id"]
            if eid not in scoped_node_ids and not ent.get("is_core"):
                continue
            if ent.get("resolution_status") == "unresolved":
                add_gap(
                    "missing_entity",
                    0.70,
                    f"实体 '{ent['canonical_name']}' ({eid}) 身份尚未消歧（unresolved），需补充强标识或来源佐证。",
                    target_entity_ids=[eid],
                    details={"reason": "unresolved_identity", "entity_type": ent["entity_type"]},
                    seed_key=f"unres:{eid}",
                )
            elif ent["entity_type"] == "company" and not ent.get("identifiers"):
                add_gap(
                    "missing_entity",
                    0.45,
                    f"企业实体 '{ent['canonical_name']}' 缺少统一社会信用代码/LEI/注册号等强标识。",
                    target_entity_ids=[eid],
                    details={"reason": "missing_strong_identifiers"},
                    seed_key=f"noid:{eid}",
                )

        # Articulation points with low diversity of verified entity neighbors (reduce hub noise)
        if latest_analysis:
            deg_map = latest_analysis.get("results", {}).get("degree", {})
            for ap in latest_analysis.get("results", {}).get("articulation_points", []):
                ap_id = ap["entity_id"]
                if ap_id not in entity_map:
                    continue
                deg_entry = deg_map.get(ap_id, {})
                deg_val = deg_entry.get("unique_neighbor_degree", deg_entry.get("total_degree", deg_entry.get("degree", 0)))
                if deg_val > 4:
                    continue
                add_gap(
                    "missing_entity",
                    0.62,
                    f"割点实体 '{entity_map[ap_id]['canonical_name']}' 在已观察图中是单一连通枢纽；需检索是否存在替代中介或关联主体。",
                    target_entity_ids=[ap_id],
                    details={"reason": "articulation_point_alternative_actor_check", "neighbor_degree": deg_val},
                    seed_key=f"ap:{ap_id}",
                )

    # 2. missing_edge: candidate links or link-prediction pairs without verified direct evidence (direction/predicate aware)
    if "missing_edge" in active_types:
        verified_directed: dict[tuple[str, str], set[str]] = {}
        verified_pairs: set[tuple[str, str]] = set()
        for c in claims:
            if c.get("claim_status") == "verified" and c.get("object_entity_id"):
                u, v = c["subject_entity_id"], c["object_entity_id"]
                verified_directed.setdefault((u, v), set()).add(str(c["predicate"]).upper())
                verified_pairs.add(tuple(sorted((u, v))))
        seen_pairs: set[tuple[str, str]] = set()
        for cl in candidate_links:
            u, v = cl["source_entity_id"], cl["target_entity_id"]
            cand_rels = {str(r).upper() for r in (cl.get("candidate_relation_types") or [])}
            existing_rels = verified_directed.get((u, v), set()) | verified_directed.get((v, u), set())
            # If candidate specifies concrete predicates, only skip when those predicates are already verified in the matching direction.
            if cand_rels:
                if cand_rels <= verified_directed.get((u, v), set()):
                    continue
            elif tuple(sorted((u, v))) in verified_pairs:
                continue
            pair = tuple(sorted((u, v)))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            add_gap(
                "missing_edge",
                0.65,
                f"候选关联 ({u} -> {v}) 尚无已核验的直接关系证据（不得作为事实引用）。",
                target_entity_ids=[u, v],
                details={
                    "reason": "candidate_link_unverified",
                    "candidate_id": cl["candidate_id"],
                    "candidate_relation_types": sorted(cand_rels),
                    "existing_verified_predicates": sorted(existing_rels),
                    "algorithm_scores": cl.get("algorithm_scores", {}),
                },
                seed_key=f"cand:{pair[0]}:{pair[1]}",
            )
        if latest_analysis:
            res = latest_analysis.get("results", {})
            for algo_name in ("adamic_adar", "resource_allocation", "common_neighbors", "jaccard"):
                for item in res.get(algo_name, [])[:5]:
                    pair = tuple(sorted((item["source_entity_id"], item["target_entity_id"])))
                    if pair in verified_pairs or pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    add_gap(
                        "missing_edge",
                        0.55,
                        f"网络算法 {algo_name} 提示 ({pair[0]} <-> {pair[1]}) 存在结构关联路径，但尚无直接证据。",
                        target_entity_ids=list(pair),
                        details={
                            "reason": "algorithm_link_prediction_gap",
                            "algorithm": algo_name,
                            "score": item.get("score"),
                            "triggering_paths": item.get("triggering_paths", []),
                        },
                        seed_key=f"lp:{pair[0]}:{pair[1]}",
                    )

    # 3. missing_role: Event nodes missing expected roles from template
    if "missing_role" in active_types:
        for ev in events:
            ev_id = ev["event_id"]
            if ev_id not in scoped_node_ids:
                continue
            expected = (
                list(event_role_templates)
                if event_role_templates
                else DEFAULT_EVENT_ROLE_TEMPLATES.get(ev.get("event_type", "generic"), DEFAULT_EVENT_ROLE_TEMPLATES["generic"])
            )
            present_roles = {
                str(c.get("role") or "").lower()
                for c in claims
                if c.get("event_id") == ev_id and c.get("claim_status") in {"verified", "supported"} and c.get("role")
            }
            missing = [r for r in expected if r.lower() not in present_roles]
            if missing:
                sev = min(0.9, 0.4 + 0.12 * len(missing))
                add_gap(
                    "missing_role",
                    sev,
                    f"事件 '{ev['title']}' ({ev.get('event_type')}) 缺少公开角色记录：{', '.join(missing)}。",
                    target_event_id=ev_id,
                    target_entity_ids=[
                        c["subject_entity_id"] for c in claims if c.get("event_id") == ev_id
                    ][:5],
                    details={"expected_roles": expected, "present_roles": sorted(present_roles), "missing_roles": missing},
                    seed_key=f"role:{ev_id}",
                )

    # 4. missing_time: claims/events missing key temporal anchors
    if "missing_time" in active_types:
        for ev in events:
            if ev["event_id"] in scoped_node_ids and not ev.get("event_date"):
                add_gap(
                    "missing_time",
                    0.50,
                    f"事件 '{ev['title']}' 缺少 event_date 时间锚点。",
                    target_event_id=ev["event_id"],
                    details={"missing_fields": ["event_date"]},
                    seed_key=f"etime:{ev['event_id']}",
                )
        for c in claims:
            if c["subject_entity_id"] not in scoped_node_ids:
                continue
            missing_fields = []
            if not c.get("event_date") and not c.get("valid_from"):
                missing_fields.append("event_date_or_valid_from")
            if not c.get("published_at"):
                missing_fields.append("published_at")
            if missing_fields:
                add_gap(
                    "missing_time",
                    0.35 if len(missing_fields) == 1 else 0.55,
                    f"Claim {c['claim_id']} ({c['predicate']}) 缺少时间字段：{', '.join(missing_fields)}。",
                    target_entity_ids=[c["subject_entity_id"]],
                    target_claim_id=c["claim_id"],
                    details={"missing_fields": missing_fields},
                    seed_key=f"ctime:{c['claim_id']}",
                )

    # 5. missing_evidence: single-family, low-reliability, missing locator, or unresolved/contradicted claims
    if "missing_evidence" in active_types:
        for c in claims:
            if c["subject_entity_id"] not in scoped_node_ids and c.get("object_entity_id") not in scoped_node_ids:
                continue
            ev_ids = c.get("evidence_ids") or []
            families: set[str] = set(c.get("independent_source_families") or [])
            reliabilities: set[str] = set()
            missing_locators = 0
            for eid in ev_ids:
                ev_rec = evidence_map.get(eid)
                if not ev_rec:
                    continue
                if not ev_rec.get("locator"):
                    missing_locators += 1
                src = source_map.get(ev_rec["source_id"])
                if src:
                    if src.get("source_family_id"):
                        families.add(src["source_family_id"])
                    reliabilities.add(src.get("reliability_class", "unknown"))

            if c["claim_status"] in {"supported", "verified"} and len(families) < 2:
                has_official = "official_primary" in reliabilities
                if c["claim_status"] == "supported":
                    add_gap(
                        "missing_evidence",
                        0.78,
                        f"Claim {c['claim_id']} ({c['predicate']}) 当前仅有 {len(families)} 个独立来源家族，需补充独立验证才能进入 Fact Graph。",
                        target_entity_ids=[c["subject_entity_id"], *([c["object_entity_id"]] if c.get("object_entity_id") else [])],
                        target_claim_id=c["claim_id"],
                        details={"independent_source_family_count": len(families), "source_families": sorted(families)},
                        seed_key=f"indep:{c['claim_id']}",
                    )
                elif not has_official:
                    add_gap(
                        "missing_evidence",
                        0.85,
                        f"Claim {c['claim_id']} ({c['predicate']}) 标为 verified 但仅有 {len(families)} 个非官方独立来源家族，需复核或补充交叉验证。",
                        target_entity_ids=[c["subject_entity_id"], *([c["object_entity_id"]] if c.get("object_entity_id") else [])],
                        target_claim_id=c["claim_id"],
                        details={"reason": "verified_without_independent_backing", "independent_source_family_count": len(families), "reliability_classes": sorted(reliabilities)},
                        seed_key=f"veraudit:{c['claim_id']}",
                    )
            if c["claim_status"] in {"candidate", "unresolved"}:
                add_gap(
                    "missing_evidence",
                    0.68,
                    f"Claim {c['claim_id']} ({c['predicate']}) 状态为 {c['claim_status']}，需要原始来源核验和反证检索。",
                    target_entity_ids=[c["subject_entity_id"], *([c["object_entity_id"]] if c.get("object_entity_id") else [])],
                    target_claim_id=c["claim_id"],
                    details={"claim_status": c["claim_status"], "reliability_classes": sorted(reliabilities)},
                    seed_key=f"unver:{c['claim_id']}",
                )
            # Always flag low-reliability backing independently (unless already refuted with counter-evidence!)
            if (
                reliabilities
                and reliabilities <= {"user_generated", "unknown"}
                and not (c["claim_status"] == "contradicted" and c.get("counter_evidence_ids"))
            ):
                add_gap(
                    "missing_evidence",
                    0.72,
                    f"Claim {c['claim_id']} 仅依赖低可靠度来源 ({', '.join(sorted(reliabilities))})，需补强官方/一手来源。",
                    target_entity_ids=[c["subject_entity_id"], *([c["object_entity_id"]] if c.get("object_entity_id") else [])],
                    target_claim_id=c["claim_id"],
                    details={"reliability_classes": sorted(reliabilities)},
                    seed_key=f"rel:{c['claim_id']}",
                )
            if missing_locators:
                add_gap(
                    "missing_evidence",
                    0.50,
                    f"Claim {c['claim_id']} 有 {missing_locators} 条证据缺少精确位置定位 (locator)。",
                    target_claim_id=c["claim_id"],
                    details={"missing_locator_count": missing_locators},
                    seed_key=f"loc:{c['claim_id']}",
                )

    gaps.sort(key=lambda g: (-g["severity"], g["gap_type"], g["gap_id"]))
    by_type: dict[str, int] = {}
    for g in gaps:
        by_type[g["gap_type"]] = by_type.get(g["gap_type"], 0) + 1

    return {
        "core_entity_id": core_entity_id,
        "neighborhood_depth": neighborhood_depth,
        "gap_count": len(gaps),
        "counts_by_type": by_type,
        "gaps": gaps,
        "disclaimer": (
            "Gaps represent items not yet observed in the collected dataset; "
            "they do NOT prove the existence of hidden actors, undisclosed deals, or secret relationships."
        ),
    }
