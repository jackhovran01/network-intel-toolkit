"""Typed NetworkX graph projections, k-hop expansion, and all 16 graph algorithms."""

from __future__ import annotations

import math
from collections import deque
from typing import Any

import networkx as nx

from .models import (
    GRAPH_PROJECTABLE_STATUSES,
    date_in_range,
    new_id,
)


def _edge_date(claim: dict[str, Any]) -> str | None:
    return claim.get("event_date") or claim.get("valid_from") or claim.get("published_at")


def _clean_float(val: Any) -> float | None:
    if val is None:
        return None
    f = float(val)
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, 6)


def build_typed_graph(
    *,
    entities: list[dict[str, Any]],
    events: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    projection_relation_types: list[str] | None = None,
    edge_statuses: list[str] | None = None,
    direction: str = "directed",
    time_window: dict[str, str] | None = None,
    include_events: bool = True,
) -> tuple[nx.MultiDiGraph | nx.MultiGraph, dict[str, Any]]:
    """Build a typed graph projection strictly honoring status, relation, and time filters.

    Candidate, contradicted, and unresolved edges are excluded from factual projections.
    """
    allowed_statuses = set(edge_statuses or ["verified"]) & GRAPH_PROJECTABLE_STATUSES
    if not allowed_statuses:
        allowed_statuses = {"verified"}
    allowed_rels = {r.upper() for r in projection_relation_types} if projection_relation_types else None
    t_from = (time_window or {}).get("from")
    t_to = (time_window or {}).get("to")

    G: nx.MultiDiGraph | nx.MultiGraph = nx.MultiGraph() if direction == "undirected" else nx.MultiDiGraph()

    entity_map = {e["entity_id"]: e for e in entities}
    event_map = {ev["event_id"]: ev for ev in events}

    for ent in entities:
        G.add_node(
            ent["entity_id"],
            node_kind="entity",
            entity_type=ent["entity_type"],
            label=ent["canonical_name"],
            is_core=bool(ent.get("is_core")),
            resolution_status=ent.get("resolution_status"),
        )

    if include_events:
        for ev in events:
            if time_window and not date_in_range(ev.get("event_date"), t_from, t_to, include_undated=True):
                continue
            G.add_node(
                ev["event_id"],
                node_kind="event",
                entity_type="event",
                event_type=ev.get("event_type"),
                label=ev["title"],
                event_date=ev.get("event_date"),
            )

    included_claims = 0
    excluded_claims = 0
    for claim in claims:
        status = claim.get("claim_status")
        if status not in allowed_statuses:
            excluded_claims += 1
            continue
        pred = str(claim.get("predicate") or "").upper()
        if allowed_rels and pred not in allowed_rels:
            excluded_claims += 1
            continue
        if time_window and not date_in_range(_edge_date(claim), t_from, t_to, include_undated=True):
            excluded_claims += 1
            continue

        subj = claim.get("subject_entity_id")
        obj = claim.get("object_entity_id")
        evt_id = claim.get("event_id")

        if obj and subj in entity_map and obj in entity_map:
            G.add_edge(
                subj,
                obj,
                key=claim["claim_id"],
                claim_id=claim["claim_id"],
                predicate=pred,
                claim_status=status,
                event_id=evt_id,
                role=claim.get("role"),
                valid_from=claim.get("valid_from"),
                valid_to=claim.get("valid_to"),
                event_date=claim.get("event_date"),
                published_at=claim.get("published_at"),
                evidence_ids=claim.get("evidence_ids", []),
                independent_source_families=claim.get("independent_source_families", []),
            )
            included_claims += 1
        elif include_events and evt_id and subj in entity_map and evt_id in G:
            # Event modeling preserved: entity -> event edge (never collapsed into entity-entity!)
            G.add_edge(
                subj,
                evt_id,
                key=claim["claim_id"],
                claim_id=claim["claim_id"],
                predicate=pred,
                claim_status=status,
                event_id=evt_id,
                role=claim.get("role"),
                valid_from=claim.get("valid_from"),
                valid_to=claim.get("valid_to"),
                event_date=claim.get("event_date"),
                published_at=claim.get("published_at"),
                evidence_ids=claim.get("evidence_ids", []),
                independent_source_families=claim.get("independent_source_families", []),
            )
            included_claims += 1
        else:
            excluded_claims += 1

    scope = {
        "projection_relation_types": sorted(allowed_rels) if allowed_rels else "ALL",
        "edge_statuses": sorted(allowed_statuses),
        "direction": direction,
        "time_window": time_window,
        "node_count": G.number_of_nodes(),
        "edge_count": G.number_of_edges(),
        "included_claims": included_claims,
        "excluded_claims": excluded_claims,
        "events_modeled_as_nodes": include_events and bool(event_map),
    }
    return G, scope


def _to_simple_undirected(G: nx.MultiDiGraph | nx.MultiGraph) -> nx.Graph:
    U = nx.Graph()
    U.add_nodes_from(G.nodes(data=True))
    for u, v, data in G.edges(data=True):
        if u == v:
            continue
        if not U.has_edge(u, v):
            U.add_edge(u, v, predicates=[data.get("predicate")], claim_ids=[data.get("claim_id")])
        else:
            U[u][v]["predicates"].append(data.get("predicate"))
            U[u][v]["claim_ids"].append(data.get("claim_id"))
    return U


def _pagerank_pure(G: nx.Graph | nx.DiGraph, alpha: float = 0.85, max_iter: int = 100, tol: float = 1e-6) -> dict[str, float]:
    """Power-iteration PageRank without requiring numpy/scipy."""
    nodes = list(G.nodes())
    n = len(nodes)
    if n == 0:
        return {}
    rank = {node: 1.0 / n for node in nodes}
    out_deg = {node: (G.out_degree(node) if G.is_directed() else G.degree(node)) for node in nodes}
    dangling = [node for node in nodes if out_deg[node] == 0]
    for _ in range(max_iter):
        prev = rank
        rank = {node: (1.0 - alpha) / n for node in nodes}
        dangling_sum = alpha * sum(prev[d] for d in dangling) / n
        for node in nodes:
            rank[node] += dangling_sum
        for u in nodes:
            if out_deg[u] == 0:
                continue
            share = alpha * prev[u] / out_deg[u]
            nbrs = G.successors(u) if G.is_directed() else G.neighbors(u)
            for v in nbrs:
                rank[v] += share
        err = sum(abs(rank[node] - prev[node]) for node in nodes)
        if err < n * tol:
            break
    return rank


def _leiden_style_communities(U: nx.Graph, *, seed: int = 42, resolution: float = 1.0) -> list[set[str]]:
    """Deterministic modularity-based communities with Leiden-style connected refinement.

    Guarantees every output community induces a connected subgraph in ``U``.
    Note: uses NetworkX Louvain initialization followed by connected-component refinement
    (pure-Python alternative when ``leidenalg``/``igraph`` are not installed).
    """
    if U.number_of_nodes() == 0:
        return []
    if U.number_of_edges() == 0:
        return [{n} for n in sorted(U.nodes())]

    raw_comms = nx.community.louvain_communities(U, seed=seed, resolution=resolution)
    refined: list[set[str]] = []
    # Refinement phase (Traag et al., 2019 spirit): split any disconnected community
    # into connected sub-communities so bridge cuts remain strictly well-formed.
    for comm in raw_comms:
        sub = U.subgraph(comm)
        for comp in nx.connected_components(sub):
            refined.append(set(comp))

    # Local merge pass if a singleton gains modularity by merging into an adjacent community.
    if len(refined) > 1:
        node_to_comm = {n: idx for idx, c in enumerate(refined) for n in c}
        changed = True
        iterations = 0
        while changed and iterations < 5:
            changed = False
            iterations += 1
            base_q = nx.community.modularity(U, [c for c in refined if c], resolution=resolution)
            for n in sorted(U.nodes()):
                cur_idx = node_to_comm[n]
                if len(refined[cur_idx]) == 1:
                    nbr_comms = {node_to_comm[nbr] for nbr in U.neighbors(n) if node_to_comm[nbr] != cur_idx}
                    best_idx = cur_idx
                    best_q = base_q
                    for cand_idx in sorted(nbr_comms):
                        refined[cur_idx].remove(n)
                        refined[cand_idx].add(n)
                        cand_q = nx.community.modularity(U, [c for c in refined if c], resolution=resolution)
                        if cand_q > best_q + 1e-9:
                            best_q = cand_q
                            best_idx = cand_idx
                        refined[cand_idx].remove(n)
                        refined[cur_idx].add(n)
                    if best_idx != cur_idx:
                        refined[cur_idx].remove(n)
                        refined[best_idx].add(n)
                        node_to_comm[n] = best_idx
                        base_q = best_q
                        changed = True
        refined = [c for c in refined if c]

    refined.sort(key=lambda c: (-len(c), sorted(c)[0]))
    return refined


def expand_neighborhood(
    *,
    entities: list[dict[str, Any]],
    events: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    seed_entity_ids: list[str],
    max_hops: int = 2,
    entity_types: list[str] | None = None,
    relation_types: list[str] | None = None,
    claim_statuses: list[str] | None = None,
    time_range: dict[str, str] | None = None,
    max_nodes: int = 500,
) -> dict[str, Any]:
    """Return a typed, bounded k-hop neighborhood preserving edge direction and provenance."""
    # Allow explicit status filter (default to verified only so candidates never leak silently).
    allowed_statuses = set(claim_statuses or ["verified"])
    allowed_entity_types = {t.lower() for t in entity_types} if entity_types else None
    allowed_rels = {r.upper() for r in relation_types} if relation_types else None
    t_from = (time_range or {}).get("from")
    t_to = (time_range or {}).get("to")

    entity_map = {e["entity_id"]: e for e in entities}
    event_map = {ev["event_id"]: ev for ev in events}

    # Build adjacency keeping direction tags
    adj: dict[str, list[tuple[str, dict[str, Any], str]]] = {}
    for c in claims:
        if c.get("claim_status") not in allowed_statuses:
            continue
        pred = str(c.get("predicate") or "").upper()
        if allowed_rels and pred not in allowed_rels:
            continue
        if time_range and not date_in_range(_edge_date(c), t_from, t_to, include_undated=True):
            continue
        subj = c["subject_entity_id"]
        target = c.get("object_entity_id") or c.get("event_id")
        if not target:
            continue
        if subj not in entity_map:
            continue
        if target not in entity_map and target not in event_map:
            continue
        adj.setdefault(subj, []).append((target, c, "outbound"))
        adj.setdefault(target, []).append((subj, c, "inbound"))

    visited_hops: dict[str, int] = {}
    paths: dict[str, list[str]] = {}
    queue: deque[str] = deque()
    for seed in seed_entity_ids:
        if seed in entity_map or seed in event_map:
            visited_hops[seed] = 0
            paths[seed] = [seed]
            queue.append(seed)

    truncated = False
    while queue:
        curr = queue.popleft()
        hop = visited_hops[curr]
        if hop >= max_hops:
            continue
        for nbr, _, _ in adj.get(curr, []):
            if nbr in visited_hops:
                continue
            nbr_type = (
                entity_map[nbr]["entity_type"]
                if nbr in entity_map
                else "event"
            )
            if allowed_entity_types and nbr_type.lower() not in allowed_entity_types:
                continue
            if len(visited_hops) >= max_nodes:
                truncated = True
                break
            visited_hops[nbr] = hop + 1
            paths[nbr] = paths[curr] + [nbr]
            queue.append(nbr)
        if truncated:
            break

    nodes_out: list[dict[str, Any]] = []
    for nid, hop in sorted(visited_hops.items(), key=lambda item: (item[1], item[0])):
        if nid in entity_map:
            e = entity_map[nid]
            nodes_out.append(
                {
                    "id": nid,
                    "node_kind": "entity",
                    "entity_type": e["entity_type"],
                    "label": e["canonical_name"],
                    "resolution_status": e["resolution_status"],
                    "is_core": e["is_core"],
                    "hop": hop,
                }
            )
        elif nid in event_map:
            ev = event_map[nid]
            nodes_out.append(
                {
                    "id": nid,
                    "node_kind": "event",
                    "entity_type": "event",
                    "event_type": ev["event_type"],
                    "label": ev["title"],
                    "event_date": ev.get("event_date"),
                    "hop": hop,
                }
            )

    edges_out: list[dict[str, Any]] = []
    seen_claims: set[str] = set()
    for nid in visited_hops:
        for nbr, c, _ in adj.get(nid, []):
            if nbr not in visited_hops:
                continue
            cid = c["claim_id"]
            if cid in seen_claims:
                continue
            seen_claims.add(cid)
            edges_out.append(
                {
                    "claim_id": cid,
                    "source": c["subject_entity_id"],
                    "target": c.get("object_entity_id") or c.get("event_id"),
                    "predicate": c["predicate"],
                    "role": c.get("role"),
                    "claim_status": c["claim_status"],
                    "valid_from": c.get("valid_from"),
                    "valid_to": c.get("valid_to"),
                    "event_date": c.get("event_date"),
                    "evidence_ids": c.get("evidence_ids", []),
                    "independent_source_families": c.get("independent_source_families", []),
                }
            )

    return {
        "seed_entity_ids": seed_entity_ids,
        "max_hops": max_hops,
        "claim_statuses": sorted(allowed_statuses),
        "relation_types": sorted(allowed_rels) if allowed_rels else "ALL",
        "time_range": time_range,
        "truncated": truncated,
        "nodes": nodes_out,
        "edges": edges_out,
        "paths_from_seeds": paths,
    }


def run_graph_algorithms(
    *,
    entities: list[dict[str, Any]],
    events: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    algorithms: list[str],
    seed_entity_ids: list[str] | None = None,
    projection_relation_types: list[str] | None = None,
    edge_statuses: list[str] | None = None,
    direction: str = "directed",
    time_window: dict[str, str] | None = None,
    max_hops: int = 3,
    top_k_predictions: int = 15,
) -> dict[str, Any]:
    """Execute requested algorithms on an explicit typed graph projection."""
    G, scope = build_typed_graph(
        entities=entities,
        events=events,
        claims=claims,
        projection_relation_types=projection_relation_types,
        edge_statuses=edge_statuses,
        direction=direction,
        time_window=time_window,
        include_events=True,
    )
    U = _to_simple_undirected(G)
    D = nx.DiGraph(G) if G.is_directed() else G.to_directed()

    # Keep only nodes connected or seed nodes for meaningful stats
    n_nodes = U.number_of_nodes()
    n_edges = U.number_of_edges()
    density = nx.density(U) if n_nodes > 1 else 0.0
    components = [sorted(c) for c in nx.connected_components(U)] if n_nodes > 0 else []

    scope["simple_undirected_edges"] = n_edges
    scope["density"] = round(density, 6)
    scope["connected_component_count"] = len(components)

    # Reliability warning based on graph sparsity/size (README Section 4.2)
    limitations: list[str] = [
        "All metrics reflect the currently observed graph projection only, not absolute real-world importance.",
        "Link prediction scores are retrieval priority hints, NOT probabilities of hidden relationships.",
    ]
    if n_nodes < 5 or n_edges < 4:
        reliability = "low"
        limitations.append("Graph is very small/sparse; centrality, community, and structural scores have low reliability.")
    elif density < 0.12 or len(components) > max(2, n_nodes // 4):
        reliability = "medium"
        limitations.append("Graph is sparse or fragmented across multiple components; interpret brokerage scores cautiously.")
    else:
        reliability = "high"

    if direction == "directed" and any(
        a in {"articulation_points", "bridges", "k_core", "burt_constraint", "effective_size", "leiden", "louvain"}
        for a in algorithms
    ):
        limitations.append(
            "Undirected-projection algorithms (articulation_points, bridges, k_core, communities, Burt metrics) "
            "were computed on an explicit undirected simple projection of the selected typed edges."
        )

    seeds = [s for s in (seed_entity_ids or []) if s in U]
    if not seeds:
        seeds = [e["entity_id"] for e in entities if e.get("is_core") and e["entity_id"] in U]

    results: dict[str, Any] = {}
    node_labels = {n: U.nodes[n].get("label", n) for n in U.nodes()}

    def _entity_only_pairs() -> list[tuple[str, str]]:
        ent_nodes = sorted(n for n in U.nodes() if U.nodes[n].get("node_kind") == "entity")
        pairs: list[tuple[str, str]] = []
        for i, u in enumerate(ent_nodes):
            for v in ent_nodes[i + 1 :]:
                if not U.has_edge(u, v):
                    pairs.append((u, v))
        return pairs

    def _common_neighbor_paths(u: str, v: str) -> list[list[str]]:
        shared = sorted(set(U.neighbors(u)) & set(U.neighbors(v)))
        return [[u, mid, v] for mid in shared[:5]]

    # Pre-compute community partition if needed by multiple outputs
    community_map: dict[str, int] | None = None
    if "louvain" in algorithms or "leiden" in algorithms or "betweenness" in algorithms:
        comms = _leiden_style_communities(U) if "leiden" in algorithms else (
            [set(c) for c in nx.community.louvain_communities(U, seed=42)] if n_edges > 0 else [{n} for n in sorted(U.nodes())]
        )
        community_map = {n: idx for idx, c in enumerate(comms) for n in c}

    for algo in algorithms:
        if algo == "typed_bfs":
            distances: dict[str, int] = {}
            bfs_paths: dict[str, list[str]] = {}
            for s in seeds:
                lengths = nx.single_source_shortest_path_length(U, s, cutoff=max_hops)
                spaths = nx.single_source_shortest_path(U, s, cutoff=max_hops)
                for target, dist in lengths.items():
                    if target not in distances or dist < distances[target]:
                        distances[target] = dist
                        bfs_paths[target] = spaths[target]
            results["typed_bfs"] = {
                "seeds": seeds,
                "max_hops": max_hops,
                "distances": dict(sorted(distances.items(), key=lambda x: (x[1], x[0]))),
                "paths": bfs_paths,
            }

        elif algo == "degree":
            if direction == "directed":
                deg_scores = {
                    n: {
                        "in_degree": D.in_degree(n),
                        "out_degree": D.out_degree(n),
                        "total_degree": D.degree(n),
                        "label": node_labels[n],
                    }
                    for n in sorted(D.nodes())
                }
            else:
                deg_scores = {
                    n: {"degree": U.degree(n), "label": node_labels[n]}
                    for n in sorted(U.nodes())
                }
            results["degree"] = deg_scores

        elif algo == "pagerank":
            if n_nodes == 0:
                results["pagerank"] = {}
            elif n_edges == 0:
                val = round(1.0 / n_nodes, 6)
                results["pagerank"] = {n: val for n in sorted(U.nodes())}
            else:
                target_g = D if direction == "directed" else U
                try:
                    pr = nx.pagerank(target_g, alpha=0.85)
                except ModuleNotFoundError:
                    pr = _pagerank_pure(target_g, alpha=0.85)
                results["pagerank"] = dict(
                    sorted(((n, _clean_float(s)) for n, s in pr.items()), key=lambda x: -(x[1] or 0.0))
                )

        elif algo == "betweenness":
            if n_nodes <= 2:
                bc = {n: 0.0 for n in sorted(U.nodes())}
            else:
                target_g = D if direction == "directed" else U
                bc = nx.betweenness_centrality(target_g, normalized=True)
            results["betweenness"] = dict(
                sorted(((n, _clean_float(s)) for n, s in bc.items()), key=lambda x: -(x[1] or 0.0))
            )

        elif algo == "louvain":
            comms = (
                sorted(
                    (sorted(c) for c in nx.community.louvain_communities(U, seed=42)),
                    key=lambda c: (-len(c), c[0]),
                )
                if n_edges > 0
                else [[n] for n in sorted(U.nodes())]
            )
            comm_idx = {n: idx for idx, c in enumerate(comms) for n in c}
            cross_edges = [
                {"source": u, "target": v, "communities": [comm_idx[u], comm_idx[v]]}
                for u, v in U.edges()
                if comm_idx[u] != comm_idx[v]
            ]
            results["louvain"] = {
                "communities": [{"community_id": i, "members": c} for i, c in enumerate(comms)],
                "modularity": _clean_float(nx.community.modularity(U, comms)) if n_edges > 0 else 0.0,
                "cross_community_edges": cross_edges,
            }

        elif algo == "leiden":
            comms = [sorted(c) for c in _leiden_style_communities(U, seed=42)]
            comm_idx = {n: idx for idx, c in enumerate(comms) for n in c}
            cross_edges = [
                {"source": u, "target": v, "communities": [comm_idx[u], comm_idx[v]]}
                for u, v in U.edges()
                if comm_idx[u] != comm_idx[v]
            ]
            results["leiden"] = {
                "implementation_note": "Deterministic Louvain + connected-component refinement (pure-Python Leiden-style fallback).",
                "communities": [{"community_id": i, "members": c} for i, c in enumerate(comms)],
                "modularity": _clean_float(nx.community.modularity(U, comms)) if n_edges > 0 else 0.0,
                "cross_community_edges": cross_edges,
            }

        elif algo == "k_core":
            core = nx.core_number(U) if n_nodes > 0 else {}
            results["k_core"] = dict(sorted(core.items(), key=lambda x: (-x[1], x[0])))

        elif algo == "articulation_points":
            aps = sorted(nx.articulation_points(U)) if n_nodes >= 3 else []
            results["articulation_points"] = [
                {"entity_id": n, "label": node_labels[n], "node_kind": U.nodes[n].get("node_kind")}
                for n in aps
            ]

        elif algo == "bridges":
            brs = list(nx.bridges(U)) if n_edges > 0 else []
            results["bridges"] = [
                {
                    "source": u,
                    "target": v,
                    "predicates": U[u][v].get("predicates", []),
                    "claim_ids": U[u][v].get("claim_ids", []),
                }
                for u, v in brs
            ]

        elif algo == "burt_constraint":
            if n_edges == 0:
                results["burt_constraint"] = {n: None for n in sorted(U.nodes())}
            else:
                bc_map = nx.constraint(U)
                results["burt_constraint"] = {
                    n: _clean_float(bc_map.get(n)) for n in sorted(U.nodes())
                }

        elif algo == "effective_size":
            if n_edges == 0:
                results["effective_size"] = {n: None for n in sorted(U.nodes())}
            else:
                es_map = nx.effective_size(U)
                results["effective_size"] = {
                    n: _clean_float(es_map.get(n)) for n in sorted(U.nodes())
                }

        elif algo == "common_neighbors":
            scored = []
            for u, v in _entity_only_pairs():
                cn = len(list(nx.common_neighbors(U, u, v)))
                if cn > 0:
                    scored.append(
                        {
                            "source_entity_id": u,
                            "target_entity_id": v,
                            "score": float(cn),
                            "score_semantics": "priority_hint_only_not_probability",
                            "triggering_paths": _common_neighbor_paths(u, v),
                        }
                    )
            scored.sort(key=lambda x: (-x["score"], x["source_entity_id"], x["target_entity_id"]))
            results["common_neighbors"] = scored[:top_k_predictions]

        elif algo == "adamic_adar":
            pairs = _entity_only_pairs()
            scored = []
            if pairs and n_edges > 0:
                for u, v, s in nx.adamic_adar_index(U, pairs):
                    if s > 0:
                        scored.append(
                            {
                                "source_entity_id": u,
                                "target_entity_id": v,
                                "score": _clean_float(s),
                                "score_semantics": "priority_hint_only_not_probability",
                                "triggering_paths": _common_neighbor_paths(u, v),
                            }
                        )
            scored.sort(key=lambda x: (-(x["score"] or 0.0), x["source_entity_id"], x["target_entity_id"]))
            results["adamic_adar"] = scored[:top_k_predictions]

        elif algo == "resource_allocation":
            pairs = _entity_only_pairs()
            scored = []
            if pairs and n_edges > 0:
                for u, v, s in nx.resource_allocation_index(U, pairs):
                    if s > 0:
                        scored.append(
                            {
                                "source_entity_id": u,
                                "target_entity_id": v,
                                "score": _clean_float(s),
                                "score_semantics": "priority_hint_only_not_probability",
                                "triggering_paths": _common_neighbor_paths(u, v),
                            }
                        )
            scored.sort(key=lambda x: (-(x["score"] or 0.0), x["source_entity_id"], x["target_entity_id"]))
            results["resource_allocation"] = scored[:top_k_predictions]

        elif algo == "jaccard":
            pairs = _entity_only_pairs()
            scored = []
            if pairs and n_edges > 0:
                for u, v, s in nx.jaccard_coefficient(U, pairs):
                    if s > 0:
                        scored.append(
                            {
                                "source_entity_id": u,
                                "target_entity_id": v,
                                "score": _clean_float(s),
                                "score_semantics": "priority_hint_only_not_probability",
                                "triggering_paths": _common_neighbor_paths(u, v),
                            }
                        )
            scored.sort(key=lambda x: (-(x["score"] or 0.0), x["source_entity_id"], x["target_entity_id"]))
            results["jaccard"] = scored[:top_k_predictions]

        elif algo == "temporal_delta":
            # Compare edges active inside time_window (or latest year) vs historical/prior baseline.
            def edge_key(c: dict[str, Any]) -> tuple[str, str, str]:
                return (
                    c["subject_entity_id"],
                    c["predicate"],
                    str(c.get("object_entity_id") or c.get("event_id") or ""),
                )

            allowed_st = set(edge_statuses or ["verified"]) & GRAPH_PROJECTABLE_STATUSES
            t_from = (time_window or {}).get("from")
            t_to = (time_window or {}).get("to")
            prior_edges: set[tuple[str, str, str]] = set()
            current_edges: set[tuple[str, str, str]] = set()
            prior_nodes: set[str] = set()
            current_nodes: set[str] = set()
            for c in claims:
                if c.get("claim_status") not in allowed_st and c.get("claim_status") != "historical":
                    continue
                ek = edge_key(c)
                dt = _edge_date(c)
                if c.get("claim_status") == "historical" or (t_from and dt and dt < t_from):
                    prior_edges.add(ek)
                    prior_nodes.update((ek[0], ek[2]))
                elif date_in_range(dt, t_from, t_to, include_undated=True):
                    current_edges.add(ek)
                    current_nodes.update((ek[0], ek[2]))
            results["temporal_delta"] = {
                "time_window": time_window,
                "added_edges": [list(x) for x in sorted(current_edges - prior_edges)],
                "removed_edges": [list(x) for x in sorted(prior_edges - current_edges)],
                "persisting_edges": [list(x) for x in sorted(current_edges & prior_edges)],
                "added_nodes": sorted(current_nodes - prior_nodes),
                "removed_nodes": sorted(prior_nodes - current_nodes),
            }

    # Summarize cross-community bridge candidates if community map computed
    bridge_candidates: list[dict[str, Any]] = []
    if community_map and n_nodes > 0:
        for n in sorted(U.nodes()):
            nbr_comms = {community_map[nbr] for nbr in U.neighbors(n)}
            if len(nbr_comms) >= 2:
                bridge_candidates.append(
                    {
                        "entity_id": n,
                        "label": node_labels[n],
                        "adjacent_communities": sorted(nbr_comms),
                        "degree": U.degree(n),
                    }
                )

    run_id = new_id("RUN")
    return {
        "analysis_run_id": run_id,
        "algorithms": list(algorithms),
        "projection": scope,
        "reliability": reliability,
        "limitations": limitations,
        "parameters": {
            "seed_entity_ids": seeds,
            "max_hops": max_hops,
            "direction": direction,
            "top_k_predictions": top_k_predictions,
        },
        "bridge_candidates": bridge_candidates,
        "results": results,
    }


def build_graph_snapshot(
    entities: list[dict[str, Any]],
    events: list[dict[str, Any]],
    claims: list[dict[str, Any]],
    candidate_links: list[dict[str, Any]],
) -> dict[str, Any]:
    """Produce a serializable snapshot of all graph layers for replayability."""
    return {
        "entities": [e["entity_id"] for e in entities],
        "events": [ev["event_id"] for ev in events],
        "verified_claims": [c["claim_id"] for c in claims if c["claim_status"] == "verified"],
        "supported_claims": [c["claim_id"] for c in claims if c["claim_status"] == "supported"],
        "historical_claims": [c["claim_id"] for c in claims if c["claim_status"] == "historical"],
        "contradicted_claims": [c["claim_id"] for c in claims if c["claim_status"] == "contradicted"],
        "candidate_links": [cl["candidate_id"] for cl in candidate_links],
    }
