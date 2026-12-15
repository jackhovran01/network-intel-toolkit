"""Lifecycle, delta, entity-merge, conflict-detection, and graph-lint operations (v0.2.0)."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any

import networkx as nx

from .models import new_id, normalize_identifier, normalize_name, utc_now_iso
from .storage import SQLiteLedger

_PARENS_RE = re.compile(r"[（(][^（）()]*[）)]")
_VOLATILE_NOTE_RE = re.compile(r"[（(][^（）()]*(?:%|亿|万|元|股东|持股|实控|前|拟|IPO)[^（）()]*[）)]")


def _strip_parenthetical(name: str) -> str:
    return _PARENS_RE.sub("", name or "").strip()


def fork_case(
    ledger: SQLiteLedger,
    src_case_id: str,
    *,
    new_case_id: str | None = None,
    new_objective: str | None = None,
    round_note: str | None = None,
) -> dict[str, Any]:
    """Clone a research case and all ledger tables into a new child case in one transaction.

    Eliminates manual entity/evidence ID remapping across iterative investigation rounds.
    """
    src_case = ledger.get_case(src_case_id)
    if src_case is None:
        raise ValueError(f"Unknown source case_id: {src_case_id}")

    dst_case_id = new_case_id or new_id("CASE")
    now = utc_now_iso()
    objective = new_objective or src_case["research_objective"]
    if round_note:
        objective = f"{objective} [forked from {src_case_id}: {round_note}]"

    # Tables whose rows clone directly with a replaced case_id (preserving all inner IDs).
    clone_tables = (
        "entities",
        "sources",
        "evidence",
        "events",
        "claims",
        "candidate_links",
        "verifications",
        "gaps",
        "frontier_tasks",
        "graph_snapshots",
    )

    counts: dict[str, int] = {}
    with ledger._lock:
        conn = ledger._conn
        conn.execute(
            """
            INSERT INTO cases (
                case_id, core_entity_id, core_name, core_type, jurisdiction,
                research_objective, time_range_json, allowed_source_classes_json,
                max_rounds, current_round, tool_call_budget, tool_calls_used,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dst_case_id,
                src_case["core_entity_id"],
                src_case["core_name"],
                src_case["core_type"],
                src_case.get("jurisdiction"),
                objective,
                json.dumps(src_case["time_range"], ensure_ascii=False) if src_case.get("time_range") else None,
                json.dumps(src_case["allowed_source_classes"], ensure_ascii=False),
                int(src_case["max_rounds"]) + 2,
                int(src_case["current_round"]),
                int(src_case["tool_call_budget"]),
                0,
                now,
                now,
            ),
        )
        for tbl in clone_tables:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()]
            other_cols = [c for c in cols if c != "case_id"]
            col_list = ", ".join(["case_id", *other_cols])
            sel_list = ", ".join(["?", *other_cols])
            cur = conn.execute(
                f"INSERT INTO {tbl} ({col_list}) SELECT {sel_list} FROM {tbl} WHERE case_id = ?",
                (dst_case_id, src_case_id),
            )
            counts[tbl] = cur.rowcount if cur.rowcount >= 0 else 0
        conn.commit()

    return {
        "parent_case_id": src_case_id,
        "case_id": dst_case_id,
        "core_entity_id": src_case["core_entity_id"],
        "cloned_counts": counts,
        "round_note": round_note,
        "created_at": now,
    }


def merge_entities(
    ledger: SQLiteLedger,
    case_id: str,
    keep_id: str,
    drop_ids: list[str],
    *,
    canonical_name: str | None = None,
    short_name: str | None = None,
    display_note: str | None = None,
) -> dict[str, Any]:
    """Transactionally merge duplicate entity rows into ``keep_id`` without losing references."""
    if not drop_ids:
        raise ValueError("drop_ids must not be empty")
    unique_drops = [d for d in dict.fromkeys(drop_ids) if d != keep_id]
    if not unique_drops:
        raise ValueError("drop_ids must contain at least one entity distinct from keep_id")

    case = ledger.get_case(case_id)
    if case is None:
        raise ValueError(f"Unknown case_id: {case_id}")
    keep_ent = ledger.get_entity(case_id, keep_id)
    if keep_ent is None:
        raise ValueError(f"keep_id not found: {keep_id}")

    dropped_ents = []
    for did in unique_drops:
        ent = ledger.get_entity(case_id, did)
        if ent is None:
            raise ValueError(f"drop_id not found: {did}")
        dropped_ents.append(ent)

    drop_set = set(unique_drops)
    now = utc_now_iso()

    # Union aliases, identifiers, role_tags, resolution_evidence_ids
    aliases: list[str] = list(keep_ent.get("aliases") or [])
    role_tags: list[str] = list(keep_ent.get("role_tags") or [])
    res_ev_ids: list[str] = list(keep_ent.get("resolution_evidence_ids") or [])
    seen_ids: set[tuple[str, str]] = {
        (str(i.get("type", "")).upper(), normalize_identifier(str(i.get("value", ""))))
        for i in (keep_ent.get("identifiers") or [])
    }
    identifiers: list[dict[str, Any]] = list(keep_ent.get("identifiers") or [])
    is_core = bool(keep_ent.get("is_core")) or any(bool(e.get("is_core")) for e in dropped_ents)

    for e in dropped_ents:
        if e["canonical_name"] != keep_ent["canonical_name"] and e["canonical_name"] not in aliases:
            aliases.append(e["canonical_name"])
        for a in e.get("aliases") or []:
            if a not in aliases and a != keep_ent["canonical_name"]:
                aliases.append(a)
        for t in e.get("role_tags") or []:
            if t not in role_tags:
                role_tags.append(t)
        for ev_id in e.get("resolution_evidence_ids") or []:
            if ev_id not in res_ev_ids:
                res_ev_ids.append(ev_id)
        for ident in e.get("identifiers") or []:
            key = (str(ident.get("type", "")).upper(), normalize_identifier(str(ident.get("value", ""))))
            if key not in seen_ids:
                seen_ids.add(key)
                identifiers.append(ident)

    claims_updated = 0
    self_loops_removed = 0
    cands_updated = 0
    gaps_updated = 0
    tasks_updated = 0

    def _remap_id(eid: str | None) -> str | None:
        return keep_id if eid in drop_set else eid

    with ledger._lock:
        conn = ledger._conn
        # 1. Update claims & delete degenerate self-loops created by merging
        claim_rows = conn.execute(
            "SELECT claim_id, subject_entity_id, object_entity_id FROM claims WHERE case_id = ?",
            (case_id,),
        ).fetchall()
        for r in claim_rows:
            s0, o0 = r["subject_entity_id"], r["object_entity_id"]
            s1, o1 = _remap_id(s0), _remap_id(o0)
            if s1 != s0 or o1 != o0:
                if o1 is not None and s1 == o1:
                    conn.execute("DELETE FROM claims WHERE case_id = ? AND claim_id = ?", (case_id, r["claim_id"]))
                    self_loops_removed += 1
                else:
                    conn.execute(
                        "UPDATE claims SET subject_entity_id = ?, object_entity_id = ?, updated_at = ? WHERE case_id = ? AND claim_id = ?",
                        (s1, o1, now, case_id, r["claim_id"]),
                    )
                    claims_updated += 1

        # 2. Update candidate_links
        cand_rows = conn.execute(
            "SELECT candidate_id, source_entity_id, target_entity_id, triggering_paths_json FROM candidate_links WHERE case_id = ?",
            (case_id,),
        ).fetchall()
        for r in cand_rows:
            s0, t0 = r["source_entity_id"], r["target_entity_id"]
            s1, t1 = _remap_id(s0), _remap_id(t0)
            paths = json.loads(r["triggering_paths_json"] or "[]")
            new_paths = [[_remap_id(n) for n in p] for p in paths]
            if s1 != s0 or t1 != t0 or new_paths != paths:
                if s1 == t1:
                    conn.execute(
                        "DELETE FROM candidate_links WHERE case_id = ? AND candidate_id = ?",
                        (case_id, r["candidate_id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE candidate_links SET source_entity_id = ?, target_entity_id = ?, triggering_paths_json = ?, updated_at = ? WHERE case_id = ? AND candidate_id = ?",
                        (s1, t1, json.dumps(new_paths, ensure_ascii=False), now, case_id, r["candidate_id"]),
                    )
                cands_updated += 1

        # 3. Update gaps target_entity_ids_json
        gap_rows = conn.execute(
            "SELECT gap_id, target_entity_ids_json FROM gaps WHERE case_id = ?",
            (case_id,),
        ).fetchall()
        for r in gap_rows:
            tids = json.loads(r["target_entity_ids_json"] or "[]")
            remapped = list(dict.fromkeys(_remap_id(x) for x in tids))
            if remapped != tids:
                conn.execute(
                    "UPDATE gaps SET target_entity_ids_json = ? WHERE case_id = ? AND gap_id = ?",
                    (json.dumps(remapped, ensure_ascii=False), case_id, r["gap_id"]),
                )
                gaps_updated += 1

        # 4. Update frontier_tasks JSON
        task_rows = conn.execute(
            "SELECT frontier_task_id, task_json FROM frontier_tasks WHERE case_id = ?",
            (case_id,),
        ).fetchall()
        for r in task_rows:
            task = json.loads(r["task_json"] or "{}")
            tids = task.get("target_entity_ids") or []
            remapped = list(dict.fromkeys(_remap_id(x) for x in tids))
            if remapped != tids:
                task["target_entity_ids"] = remapped
                conn.execute(
                    "UPDATE frontier_tasks SET task_json = ?, updated_at = ? WHERE case_id = ? AND frontier_task_id = ?",
                    (json.dumps(task, ensure_ascii=False), now, case_id, r["frontier_task_id"]),
                )
                tasks_updated += 1

        # 5. Preserve core pointer if a dropped node happened to be marked core
        if case["core_entity_id"] in drop_set:
            conn.execute(
                "UPDATE cases SET core_entity_id = ?, updated_at = ? WHERE case_id = ?",
                (keep_id, now, case_id),
            )

        # 6. Update kept entity metadata & delete dropped rows
        merged_meta = dict(keep_ent.get("metadata") or {})
        merged_meta.setdefault("merged_entity_ids", [])
        merged_meta["merged_entity_ids"] = list(dict.fromkeys([*merged_meta["merged_entity_ids"], *unique_drops]))
        conn.execute(
            """
            UPDATE entities SET
                canonical_name = ?, short_name = ?, display_note = ?,
                role_tags_json = ?, aliases_json = ?, identifiers_json = ?,
                resolution_evidence_ids_json = ?, is_core = ?, metadata_json = ?, updated_at = ?
            WHERE case_id = ? AND entity_id = ?
            """,
            (
                canonical_name or keep_ent["canonical_name"],
                short_name if short_name is not None else keep_ent.get("short_name"),
                display_note if display_note is not None else keep_ent.get("display_note"),
                json.dumps(role_tags, ensure_ascii=False),
                json.dumps(list(dict.fromkeys(aliases)), ensure_ascii=False),
                json.dumps(identifiers, ensure_ascii=False),
                json.dumps(res_ev_ids, ensure_ascii=False),
                1 if is_core else 0,
                json.dumps(merged_meta, ensure_ascii=False),
                now,
                case_id,
                keep_id,
            ),
        )
        for did in unique_drops:
            conn.execute("DELETE FROM entities WHERE case_id = ? AND entity_id = ?", (case_id, did))
        conn.commit()

    return {
        "case_id": case_id,
        "keep_id": keep_id,
        "dropped_ids": unique_drops,
        "claims_updated": claims_updated,
        "self_loops_removed": self_loops_removed,
        "candidate_links_updated": cands_updated,
        "gaps_updated": gaps_updated,
        "frontier_tasks_updated": tasks_updated,
    }


def detect_conflicts(ledger: SQLiteLedger, case_id: str) -> list[dict[str, Any]]:
    """Automatically surface conflicting claims sharing the same (subject, predicate, target)."""
    claims = ledger.list_claims(case_id)
    entities = {e["entity_id"]: e["canonical_name"] for e in ledger.list_entities(case_id)}
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for c in claims:
        tgt = c.get("object_entity_id") or c.get("event_id") or ""
        grouped[(c["subject_entity_id"], c["predicate"], tgt)].append(c)

    conflicts: list[dict[str, Any]] = []
    for (subj, pred, tgt), group in sorted(grouped.items()):
        if len(group) < 2:
            continue
        statuses = {c["claim_status"] for c in group}
        reasons: list[str] = []

        # 1. Status contradiction (both asserted and contradicted)
        if (statuses & {"verified", "supported"}) and ("contradicted" in statuses):
            reasons.append("status_contradiction")

        # 2. Numeric value divergence (e.g. 90% vs 40% stake, 100% vs 40%)
        nums = [
            (c["claim_id"], float(c["numeric_value"]), c.get("unit") or "", c.get("currency") or "")
            for c in group
            if c.get("numeric_value") is not None
        ]
        if len(nums) >= 2:
            vals = {round(v, 4) for _, v, _, _ in nums}
            units = {(u, cur) for _, _, u, cur in nums if u or cur}
            if len(vals) > 1 and len(units) <= 1:
                reasons.append("numeric_value_divergence")

        # 3. Direction mismatch (e.g. forward vs reverse share)
        dirs = {c.get("direction_note") for c in group if c.get("direction_note")}
        if len(dirs) > 1:
            reasons.append("direction_note_mismatch")

        if reasons:
            conflicts.append(
                {
                    "subject_entity_id": subj,
                    "subject_name": entities.get(subj, subj),
                    "predicate": pred,
                    "target_id": tgt,
                    "target_name": entities.get(tgt, tgt),
                    "reasons": reasons,
                    "claim_ids": [c["claim_id"] for c in group],
                    "claims_summary": [
                        {
                            "claim_id": c["claim_id"],
                            "claim_status": c["claim_status"],
                            "numeric_value": c.get("numeric_value"),
                            "unit": c.get("unit"),
                            "currency": c.get("currency"),
                            "direction_note": c.get("direction_note"),
                            "source_claim_type": c.get("source_claim_type"),
                            "valid_from": c.get("valid_from"),
                            "valid_to": c.get("valid_to"),
                        }
                        for c in group
                    ],
                }
            )
    return conflicts


def lint_graph(ledger: SQLiteLedger, case_id: str) -> dict[str, Any]:
    """Run fast structural & data-quality checks on a case ledger."""
    case = ledger.get_case(case_id)
    if case is None:
        raise ValueError(f"Unknown case_id: {case_id}")
    entities = ledger.list_entities(case_id)
    events = ledger.list_events(case_id)
    claims = ledger.list_claims(case_id)
    evidence_ids = {ev["evidence_id"] for ev in ledger.list_evidence(case_id)}
    ent_map = {e["entity_id"]: e for e in entities}

    # 1. Connected components on projectable claims
    G = nx.Graph()
    for e in entities:
        G.add_node(e["entity_id"])
    for c in claims:
        if c["claim_status"] not in {"verified", "supported", "historical"}:
            continue
        tgt = c.get("object_entity_id") or c.get("event_id")
        if tgt:
            G.add_edge(c["subject_entity_id"], tgt)

    components = sorted([sorted(comp) for comp in nx.connected_components(G)], key=lambda c: (-len(c), c[0]))
    isolated_components = [
        [{"entity_id": nid, "name": ent_map[nid]["canonical_name"] if nid in ent_map else nid} for nid in comp]
        for comp in components[1:]
    ] if len(components) > 1 else []

    # 2. Fuzzy duplicate entity names (strip volatile parenthetical notes!)
    by_base_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
    volatile_names: list[dict[str, str]] = []
    for e in entities:
        raw = e["canonical_name"]
        base = normalize_name(_strip_parenthetical(raw))
        if base and len(base) >= 2:
            by_base_name[base].append(e)
        if _VOLATILE_NOTE_RE.search(raw):
            volatile_names.append({"entity_id": e["entity_id"], "canonical_name": raw})

    duplicate_name_candidates = [
        {
            "normalized_base_name": base,
            "entities": [{"entity_id": x["entity_id"], "canonical_name": x["canonical_name"], "entity_type": x["entity_type"]} for x in group],
        }
        for base, group in sorted(by_base_name.items())
        if len(group) > 1
    ]

    # 3. Identifier collisions (USCC / AMAC / DOMAIN)
    by_ident: dict[tuple[str, str], list[str]] = defaultdict(list)
    for e in entities:
        for ident in e.get("identifiers") or []:
            key = (str(ident.get("type", "")).upper(), normalize_identifier(str(ident.get("value", ""))))
            if key[0] and key[1]:
                by_ident[key].append(e["entity_id"])
    identifier_collisions = [
        {"type": k[0], "value": k[1], "entity_ids": eids}
        for k, eids in sorted(by_ident.items())
        if len(set(eids)) > 1
    ]

    # 4. Dangling evidence / missing entity refs
    known_targets = set(ent_map.keys()) | {ev["event_id"] for ev in events}
    dangling_evidence: list[dict[str, Any]] = []
    dangling_entities: list[dict[str, Any]] = []
    for c in claims:
        missing_ev = [eid for eid in (c.get("evidence_ids") or []) if eid not in evidence_ids]
        if missing_ev:
            dangling_evidence.append({"claim_id": c["claim_id"], "missing_evidence_ids": missing_ev})
        if c["subject_entity_id"] not in ent_map:
            dangling_entities.append({"claim_id": c["claim_id"], "field": "subject_entity_id", "id": c["subject_entity_id"]})
        tgt = c.get("object_entity_id") or c.get("event_id")
        if tgt and tgt not in known_targets:
            dangling_entities.append({"claim_id": c["claim_id"], "field": "target_id", "id": tgt})

    # 5. Claim conflicts
    conflicts = detect_conflicts(ledger, case_id)

    issue_count = (
        len(isolated_components)
        + len(duplicate_name_candidates)
        + len(identifier_collisions)
        + len(dangling_evidence)
        + len(dangling_entities)
        + len(conflicts)
    )
    return {
        "case_id": case_id,
        "healthy": issue_count == 0,
        "issue_count": issue_count,
        "component_count": len(components),
        "main_component_size": len(components[0]) if components else 0,
        "isolated_components": isolated_components,
        "duplicate_name_candidates": duplicate_name_candidates,
        "identifier_collisions": identifier_collisions,
        "volatile_canonical_names": volatile_names,
        "dangling_evidence": dangling_evidence,
        "dangling_entities": dangling_entities,
        "conflicts": conflicts,
    }


def diff_cases(ledger: SQLiteLedger, old_case_id: str, new_case_id: str, *, top_movers: int = 8) -> dict[str, Any]:
    """Compare two research cases (typically parent vs forked round) and summarize growth & shifts."""
    old_case = ledger.get_case(old_case_id)
    new_case = ledger.get_case(new_case_id)
    if old_case is None or new_case is None:
        raise ValueError(f"Both cases must exist: old={old_case_id}, new={new_case_id}")

    old_ents = {e["entity_id"]: e for e in ledger.list_entities(old_case_id)}
    new_ents = {e["entity_id"]: e for e in ledger.list_entities(new_case_id)}
    old_srcs = {s["canonical_url"]: s for s in ledger.list_sources(old_case_id, include_text=False)}
    new_srcs = {s["canonical_url"]: s for s in ledger.list_sources(new_case_id, include_text=False)}
    old_evts = {e["event_id"]: e for e in ledger.list_events(old_case_id)}
    new_evts = {e["event_id"]: e for e in ledger.list_events(new_case_id)}
    old_clms = {c["claim_id"]: c for c in ledger.list_claims(old_case_id)}
    new_clms = {c["claim_id"]: c for c in ledger.list_claims(new_case_id)}
    old_cands = {c["candidate_id"] for c in ledger.list_candidate_links(old_case_id)}
    new_cands = {c["candidate_id"] for c in ledger.list_candidate_links(new_case_id)}

    status_transitions = []
    for cid in sorted(set(old_clms) & set(new_clms)):
        if old_clms[cid]["claim_status"] != new_clms[cid]["claim_status"]:
            status_transitions.append(
                {
                    "claim_id": cid,
                    "from_status": old_clms[cid]["claim_status"],
                    "to_status": new_clms[cid]["claim_status"],
                }
            )

    def _bc(claims_map: dict[str, dict[str, Any]]) -> dict[str, float]:
        G = nx.Graph()
        for c in claims_map.values():
            if c["claim_status"] in {"verified", "supported", "historical"} and c.get("object_entity_id"):
                G.add_edge(c["subject_entity_id"], c["object_entity_id"])
        if G.number_of_nodes() <= 2:
            return {n: 0.0 for n in G.nodes()}
        return nx.betweenness_centrality(G, normalized=True)

    bc_old = _bc(old_clms)
    bc_new = _bc(new_clms)
    movers = []
    for nid in set(bc_old) | set(bc_new):
        d = bc_new.get(nid, 0.0) - bc_old.get(nid, 0.0)
        if abs(d) >= 0.01:
            movers.append(
                {
                    "entity_id": nid,
                    "name": new_ents.get(nid, old_ents.get(nid, {})).get("canonical_name", nid),
                    "old_betweenness": round(bc_old.get(nid, 0.0), 4),
                    "new_betweenness": round(bc_new.get(nid, 0.0), 4),
                    "delta": round(d, 4),
                }
            )
    movers.sort(key=lambda x: -abs(x["delta"]))

    return {
        "old_case_id": old_case_id,
        "new_case_id": new_case_id,
        "new_entities_count": len(set(new_ents) - set(old_ents)),
        "removed_entities_count": len(set(old_ents) - set(new_ents)),
        "new_sources_count": len(set(new_srcs) - set(old_srcs)),
        "new_events_count": len(set(new_evts) - set(old_evts)),
        "new_claims_count": len(set(new_clms) - set(old_clms)),
        "new_candidates_count": len(new_cands - old_cands),
        "new_entities": [new_ents[eid]["canonical_name"] for eid in sorted(set(new_ents) - set(old_ents))][:30],
        "new_sources": [new_srcs[u]["url"] for u in sorted(set(new_srcs) - set(old_srcs))][:30],
        "status_transitions": status_transitions,
        "betweenness_movers": movers[:top_movers],
    }
