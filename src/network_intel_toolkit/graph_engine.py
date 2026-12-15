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


def _claim_in_time_window(claim: dict[str, Any], t_from: str | None, t_to: str | None, *, include_undated: bool = True) -> bool:
    """Return True if claim's validity interval or event date overlaps ``[t_from, t_to]``."""
    if not t_from and not t_to:
        return True
    v_from = claim.get("valid_from")
    v_to = claim.get("valid_to")
    if v_from or v_to:
        if v_from and t_to and v_from > t_to:
            return False
        if v_to and t_from and v_to < t_from:
            return False
        return True
    return date_in_range(_edge_date(claim), t_from, t_to, include_undated=include_undated)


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
        if time_window and not _claim_in_time_window(claim, t_from, t_to, include_undated=True):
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
            U.add_edge(u, v, weight=1.0, predicates=[data.get("predicate")], claim_ids=[data.get("claim_id")])
        else:
            U[u][v]["weight"] += 1.0
            U[u][v]["predicates"].append(data.get("predicate"))
            U[u][v]["claim_ids"].append(data.get("claim_id"))
    return U


def _to_weighted_digraph(G: nx.MultiDiGraph | nx.MultiGraph) -> nx.DiGraph:
    """Aggregate parallel MultiDiGraph edges into a weighted DiGraph preserving edge multiplicity."""
    D = nx.DiGraph()
    D.add_nodes_from(G.nodes(data=True))
    for u, v, data in G.edges(data=True):
        if u == v:
            continue
        if not D.has_edge(u, v):
            D.add_edge(u, v, weight=1.0, predicates=[data.get("predicate")], claim_ids=[data.get("claim_id")])
        else:
            D[u][v]["weight"] += 1.0
            D[u][v]["predicates"].append(data.get("predicate"))
            D[u][v]["claim_ids"].append(data.get("claim_id"))
        if not G.is_directed():
            if not D.has_edge(v, u):
                D.add_edge(v, u, weight=1.0, predicates=[data.get("predicate")], claim_ids=[data.get("claim_id")])
            else:
                D[v][u]["weight"] += 1.0
                D[v][u]["predicates"].append(data.get("predicate"))
                D[v][u]["claim_ids"].append(data.get("claim_id"))
    return D


def _to_entity_only_undirected(U: nx.Graph) -> nx.Graph:
    """Return undirected subgraph containing ONLY entity nodes and direct entity-to-entity edges."""
    ent_nodes = [n for n, attrs in U.nodes(data=True) if attrs.get("node_kind") == "entity"]
    return U.subgraph(ent_nodes).copy()


def _pagerank_pure(
    G: nx.Graph | nx.DiGraph,
    alpha: float = 0.85,
    max_iter: int = 100,
    tol: float = 1e-6,
    weight: str | None = "weight",
) -> dict[str, float]:
    """Weighted power-iteration PageRank without requiring numpy/scipy."""
    nodes = list(G.nodes())
    n = len(nodes)
    if n == 0:
        return {}
    rank = {node: 1.0 / n for node in nodes}
    out_weight: dict[str, float] = {}
    for node in nodes:
        if G.is_directed():
            out_weight[node] = sum(float(data.get(weight, 1.0)) if weight else 1.0 for _, _, data in G.out_edges(node, data=True))
        else:
            out_weight[node] = sum(float(data.get(weight, 1.0)) if weight else 1.0 for _, _, data in G.edges(node, data=True))
    dangling = [node for node in nodes if out_weight[node] <= 0.0]
    for _ in range(max_iter):
        prev = rank
        rank = {node: (1.0 - alpha) / n for node in nodes}
        dangling_sum = alpha * sum(prev[d] for d in dangling) / n
        for node in nodes:
            rank[node] += dangling_sum
        for u in nodes:
            ow = out_weight[u]
            if ow <= 0.0:
                continue
            edges = G.out_edges(u, data=True) if G.is_directed() else G.edges(u, data=True)
            for _, v, data in edges:
                w = float(data.get(weight, 1.0)) if weight else 1.0
                rank[v] += alpha * prev[u] * (w / ow)
        err = sum(abs(rank[node] - prev[node]) for node in nodes)
        if err < n * tol:
            break
    return rank


def _leiden_style_communities(U: nx.Graph, *, seed: int = 42, resolution: float = 1.0) -> list[set[str]]:
    """Deterministic modularity-based communities with Leiden-style connected refinement.

    Guarantees every output community induces a connected subgraph in ``U``.
    Uses NetworkX Louvain initialization + connected-component refinement + O(deg)
    incremental delta-modularity singleton merging (pure-Python fallback when
    ``leidenalg``/``igraph`` are not installed).
    """
    if U.number_of_nodes() == 0:
        return []
    if U.number_of_edges() == 0:
        return [{n} for n in sorted(U.nodes())]

    raw_comms = nx.community.louvain_communities(U, weight="weight", seed=seed, resolution=resolution)
    refined: list[set[str]] = []
    # Refinement phase (Traag et al., 2019 spirit): split any disconnected community
    # into connected sub-communities so bridge cuts remain strictly well-formed.
    for comm in raw_comms:
        sub = U.subgraph(comm)
        for comp in nx.connected_components(sub):
            refined.append(set(comp))

    # Fast O(deg) incremental delta-modularity singleton merge pass
    m = sum(float(d.get("weight", 1.0)) for _, _, d in U.edges(data=True))
    if len(refined) > 1 and m > 0.0:
        node_deg = {
            n: sum(float(d.get("weight", 1.0)) for _, _, d in U.edges(n, data=True))
            for n in U.nodes()
        }
        node_to_comm = {n: idx for idx, c in enumerate(refined) for n in c}
        comm_tot_deg = [sum(node_deg[x] for x in c) for c in refined]

        changed = True
        iterations = 0
        while changed and iterations < 5:
            changed = False
            iterations += 1
            for n in sorted(U.nodes()):
                cur_idx = node_to_comm[n]
                if len(refined[cur_idx]) != 1:
                    continue
                k_i = node_deg[n]
                k_i_in: dict[int, float] = {}
                for nbr, edata in U[n].items():
                    c_nbr = node_to_comm[nbr]
                    if c_nbr != cur_idx:
                        k_i_in[c_nbr] = k_i_in.get(c_nbr, 0.0) + float(edata.get("weight", 1.0))
                best_idx = cur_idx
                best_dq = 0.0
                for cand_idx, w_ic in sorted(k_i_in.items()):
                    # Exact delta Q for moving singleton n (no self-loop) into community cand_idx
                    dq = (w_ic / m) - resolution * (k_i * comm_tot_deg[cand_idx]) / (2.0 * m * m)
                    if dq > best_dq + 1e-12:
                        best_dq = dq
                        best_idx = cand_idx
                if best_idx != cur_idx:
                    refined[cur_idx].remove(n)
                    refined[best_idx].add(n)
                    comm_tot_deg[cur_idx] -= k_i
                    comm_tot_deg[best_idx] += k_i
                    node_to_comm[n] = best_idx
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
        if time_range and not _claim_in_time_window(c, t_from, t_to, include_undated=True):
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
    include_events: bool = True,
) -> dict[str, Any]:
    """Execute requested algorithms on an explicit typed graph projection.

    Link prediction algorithms (``common_neighbors``, ``adamic_adar``,
    ``resource_allocation``, ``jaccard``) ALWAYS execute strictly on the
    entity-only direct-relation subgraph so event co-participation never leaks
    into direct link predictions; event co-participation pairs are returned
    separately under ``co_participation_hints``.
    """
    G, scope = build_typed_graph(
        entities=entities,
        events=events,
        claims=claims,
        projection_relation_types=projection_relation_types,
        edge_statuses=edge_statuses,
        direction=direction,
        time_window=time_window,
        include_events=include_events,
    )
    U = _to_simple_undirected(G)
    D = _to_weighted_digraph(G)
    E_U = _to_entity_only_undirected(U)

    # Keep only nodes connected or seed nodes for meaningful stats
    n_nodes = U.number_of_nodes()
    n_edges = U.number_of_edges()
    density = nx.density(U) if n_nodes > 1 else 0.0
    components = [sorted(c) for c in nx.connected_components(U)] if n_nodes > 0 else []

    scope["simple_undirected_edges"] = n_edges
    scope["entity_only_nodes"] = E_U.number_of_nodes()
    scope["entity_only_edges"] = E_U.number_of_edges()
    scope["parallel_edges_aggregated_by_weight"] = True
    scope["density"] = round(density, 6)
    scope["connected_component_count"] = len(components)

    # Reliability warning based on graph sparsity/size (README Section 4.2)
    limitations: list[str] = [
        "All metrics reflect the currently observed graph projection only, not absolute real-world importance.",
        "Link prediction scores are retrieval priority hints, NOT probabilities of hidden relationships.",
        "Link prediction runs strictly on the entity-only direct-relation subgraph; event co-participation is reported separately in co_participation_hints.",
    ]
    if scope.get("events_modeled_as_nodes"):
        limitations.append(
            "Event nodes exist in the mixed typed graph; structural metrics (betweenness/articulation/communities) include event edges — inspect node_kind to distinguish entity vs event nodes."
        )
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
            "were computed on an explicit weighted undirected simple projection of the selected typed edges."
        )

    seeds = [s for s in (seed_entity_ids or []) if s in U]
    if not seeds:
        seeds = [e["entity_id"] for e in entities if e.get("is_core") and e["entity_id"] in U]

    results: dict[str, Any] = {}
    node_labels = {n: U.nodes[n].get("label", n) for n in U.nodes()}

    def _entity_only_pairs() -> list[tuple[str, str]]:
        ent_nodes = sorted(E_U.nodes())
        pairs: list[tuple[str, str]] = []
        for i, u in enumerate(ent_nodes):
            for v in ent_nodes[i + 1 :]:
                if not E_U.has_edge(u, v):
                    pairs.append((u, v))
        return pairs

    def _common_neighbor_paths(u: str, v: str) -> list[list[str]]:
        shared = sorted(set(E_U.neighbors(u)) & set(E_U.neighbors(v)))
        return [[u, mid, v] for mid in shared[:5]]

    # Collect event co-participation hints separately (never mixed into direct link prediction!)
    co_participation_hints: list[dict[str, Any]] = []
    if scope.get("events_modeled_as_nodes"):
        seen_cop: dict[tuple[str, str], list[str]] = {}
        for node, attrs in U.nodes(data=True):
            if attrs.get("node_kind") != "event":
                continue
            participants = sorted(
                nbr for nbr in U.neighbors(node) if U.nodes[nbr].get("node_kind") == "entity"
            )
            for i, u in enumerate(participants):
                for v in participants[i + 1 :]:
                    if not E_U.has_edge(u, v):
                        seen_cop.setdefault((u, v), []).append(node)
        for (u, v), ev_ids in sorted(seen_cop.items()):
            co_participation_hints.append(
                {
                    "source_entity_id": u,
                    "target_entity_id": v,
                    "shared_event_ids": sorted(ev_ids),
                    "semantics": "co_participation_is_not_direct_relationship",
                }
            )

    # Pre-compute community partition if needed by multiple outputs
    community_map: dict[str, int] | None = None
    if "louvain" in algorithms or "leiden" in algorithms or "betweenness" in algorithms:
        comms = _leiden_style_communities(U) if "leiden" in algorithms else (
            [set(c) for c in nx.community.louvain_communities(U, weight="weight", seed=42)] if n_edges > 0 else [{n} for n in sorted(U.nodes())]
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
                        "in_degree": G.in_degree(n),
                        "out_degree": G.out_degree(n),
                        "total_degree": G.degree(n),
                        "unique_neighbor_degree": U.degree(n),
                        "node_kind": U.nodes[n].get("node_kind"),
                        "label": node_labels[n],
                    }
                    for n in sorted(G.nodes())
                }
            else:
                deg_scores = {
                    n: {
                        "degree": G.degree(n),
                        "unique_neighbor_degree": U.degree(n),
                        "node_kind": U.nodes[n].get("node_kind"),
                        "label": node_labels[n],
                    }
                    for n in sorted(G.nodes())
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
                    pr = nx.pagerank(target_g, alpha=0.85, weight="weight")
                except ModuleNotFoundError:
                    pr = _pagerank_pure(target_g, alpha=0.85, weight="weight")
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
                    (sorted(c) for c in nx.community.louvain_communities(U, weight="weight", seed=42)),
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
                "modularity": _clean_float(nx.community.modularity(U, comms, weight="weight")) if n_edges > 0 else 0.0,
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
                "implementation_note": "Deterministic Louvain + connected-component refinement + incremental delta-Q singleton merging (pure-Python Leiden-style fallback).",
                "communities": [{"community_id": i, "members": c} for i, c in enumerate(comms)],
                "modularity": _clean_float(nx.community.modularity(U, comms, weight="weight")) if n_edges > 0 else 0.0,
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
                if U.nodes[n].get("node_kind") == "entity"
            ]
            if any(U.nodes[n].get("node_kind") != "entity" for n in aps):
                results["event_articulation_points"] = [
                    {"event_id": n, "label": node_labels[n], "node_kind": U.nodes[n].get("node_kind")}
                    for n in aps
                    if U.nodes[n].get("node_kind") != "entity"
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
            if E_U.number_of_edges() == 0:
                results["burt_constraint"] = {n: None for n in sorted(E_U.nodes())}
            else:
                bc_map = nx.constraint(E_U, weight="weight")
                results["burt_constraint"] = {
                    n: _clean_float(bc_map.get(n)) for n in sorted(E_U.nodes())
                }

        elif algo == "effective_size":
            if E_U.number_of_edges() == 0:
                results["effective_size"] = {n: None for n in sorted(E_U.nodes())}
            else:
                es_map = nx.effective_size(E_U, weight="weight")
                results["effective_size"] = {
                    n: _clean_float(es_map.get(n)) for n in sorted(E_U.nodes())
                }

        elif algo == "common_neighbors":
            scored = []
            for u, v in _entity_only_pairs():
                cn = len(list(nx.common_neighbors(E_U, u, v)))
                if cn > 0:
                    scored.append(
                        {
                            "source_entity_id": u,
                            "target_entity_id": v,
                            "score": float(cn),
                            "score_semantics": "priority_hint_only_not_probability",
                            "projection_scope": "entity_only",
                            "triggering_paths": _common_neighbor_paths(u, v),
                        }
                    )
            scored.sort(key=lambda x: (-x["score"], x["source_entity_id"], x["target_entity_id"]))
            results["common_neighbors"] = scored[:top_k_predictions]

        elif algo == "adamic_adar":
            pairs = _entity_only_pairs()
            scored = []
            if pairs and E_U.number_of_edges() > 0:
                for u, v, s in nx.adamic_adar_index(E_U, pairs):
                    if s > 0:
                        scored.append(
                            {
                                "source_entity_id": u,
                                "target_entity_id": v,
                                "score": _clean_float(s),
                                "score_semantics": "priority_hint_only_not_probability",
                                "projection_scope": "entity_only",
                                "triggering_paths": _common_neighbor_paths(u, v),
                            }
                        )
            scored.sort(key=lambda x: (-(x["score"] or 0.0), x["source_entity_id"], x["target_entity_id"]))
            results["adamic_adar"] = scored[:top_k_predictions]

        elif algo == "resource_allocation":
            pairs = _entity_only_pairs()
            scored = []
            if pairs and E_U.number_of_edges() > 0:
                for u, v, s in nx.resource_allocation_index(E_U, pairs):
                    if s > 0:
                        scored.append(
                            {
                                "source_entity_id": u,
                                "target_entity_id": v,
                                "score": _clean_float(s),
                                "score_semantics": "priority_hint_only_not_probability",
                                "projection_scope": "entity_only",
                                "triggering_paths": _common_neighbor_paths(u, v),
                            }
                        )
            scored.sort(key=lambda x: (-(x["score"] or 0.0), x["source_entity_id"], x["target_entity_id"]))
            results["resource_allocation"] = scored[:top_k_predictions]

        elif algo == "jaccard":
            pairs = _entity_only_pairs()
            scored = []
            if pairs and E_U.number_of_edges() > 0:
                for u, v, s in nx.jaccard_coefficient(E_U, pairs):
                    if s > 0:
                        scored.append(
                            {
                                "source_entity_id": u,
                                "target_entity_id": v,
                                "score": _clean_float(s),
                                "score_semantics": "priority_hint_only_not_probability",
                                "projection_scope": "entity_only",
                                "triggering_paths": _common_neighbor_paths(u, v),
                            }
                        )
            scored.sort(key=lambda x: (-(x["score"] or 0.0), x["source_entity_id"], x["target_entity_id"]))
            results["jaccard"] = scored[:top_k_predictions]

        elif algo == "temporal_delta":
            # Compare validity intervals against time_window so ongoing edges are NOT misreported as removed!
            def edge_key(c: dict[str, Any]) -> tuple[str, str, str]:
                return (
                    c["subject_entity_id"],
                    str(c["predicate"]).upper(),
                    str(c.get("object_entity_id") or c.get("event_id") or ""),
                )

            allowed_st = set(edge_statuses or ["verified"]) & GRAPH_PROJECTABLE_STATUSES
            allowed_rels = {r.upper() for r in projection_relation_types} if projection_relation_types else None
            t_from = (time_window or {}).get("from")
            t_to = (time_window or {}).get("to")
            prior_edges: set[tuple[str, str, str]] = set()
            current_edges: set[tuple[str, str, str]] = set()
            prior_nodes: set[str] = set()
            current_nodes: set[str] = set()
            undated_excluded: list[list[str]] = []

            for c in claims:
                st = c.get("claim_status")
                if st not in allowed_st and st != "historical":
                    continue
                pred = str(c.get("predicate") or "").upper()
                if allowed_rels and pred not in allowed_rels:
                    continue
                ek = edge_key(c)
                v_from = c.get("valid_from")
                v_to = c.get("valid_to")
                evt_dt = c.get("event_date") or c.get("published_at")
                start_dt = v_from or evt_dt

                if not start_dt and not v_to and st != "historical":
                    undated_excluded.append(list(ek))
                    continue

                # Determine presence in prior window (< t_from) and current window ([t_from, t_to]).
                in_prior = False
                in_current = False
                if st == "historical":
                    in_prior = True
                    # Still overlaps current window only if valid_to >= t_from
                    if t_from and v_to and v_to >= t_from and (not t_to or start_dt is None or start_dt <= t_to):
                        in_current = True
                elif t_from:
                    if v_from:
                        # Interval-based relation (e.g. OWNS / ongoing SUPPLIES)
                        if v_from < t_from:
                            in_prior = True
                            if v_to is None or v_to >= t_from:
                                in_current = True
                        elif not t_to or v_from <= t_to:
                            in_current = True
                    elif start_dt:
                        if start_dt < t_from:
                            in_prior = True
                            if v_to and v_to >= t_from:
                                in_current = True
                        elif not t_to or start_dt <= t_to:
                            in_current = True
                else:
                    if date_in_range(start_dt, t_from, t_to, include_undated=False):
                        in_current = True

                if in_prior:
                    prior_edges.add(ek)
                    prior_nodes.update((ek[0], ek[2]))
                if in_current:
                    current_edges.add(ek)
                    current_nodes.update((ek[0], ek[2]))

            results["temporal_delta"] = {
                "time_window": time_window,
                "projection_relation_types": sorted(allowed_rels) if allowed_rels else "ALL",
                "added_edges": [list(x) for x in sorted(current_edges - prior_edges)],
                "removed_edges": [list(x) for x in sorted(prior_edges - current_edges)],
                "persisting_edges": [list(x) for x in sorted(current_edges & prior_edges)],
                "added_nodes": sorted(current_nodes - prior_nodes),
                "removed_nodes": sorted(prior_nodes - current_nodes),
                "undated_edges_excluded": sorted(undated_excluded),
            }

    # Summarize cross-community bridge candidates if community map computed
    bridge_candidates: list[dict[str, Any]] = []
    if community_map and n_nodes > 0:
        for n in sorted(U.nodes()):
            if U.nodes[n].get("node_kind") != "entity":
                continue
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

    # Build uniform node-metric envelope (`results_normalized`) so callers never hit
    # inconsistent shapes across algorithms (e.g. KeyError: 'scores'), while keeping
    # legacy `results` 100% backward compatible.
    results_normalized: dict[str, dict[str, Any]] = {}
    for metric_name in ("pagerank", "betweenness", "k_core", "burt_constraint", "effective_size", "degree"):
        if metric_name not in results:
            continue
        raw = results[metric_name]
        scores_map: dict[str, float] = {}
        if isinstance(raw, dict):
            for nid, val in raw.items():
                if isinstance(val, dict):
                    num = val.get("total_degree", val.get("degree"))
                else:
                    num = val
                if isinstance(num, (int, float)):
                    scores_map[nid] = float(num)
        ranked = sorted(scores_map.items(), key=lambda kv: (-kv[1], kv[0]))
        results_normalized[metric_name] = {
            "metric": metric_name,
            "scores": scores_map,
            "top_k": [
                {"entity_id": nid, "label": node_labels.get(nid, nid), "score": sc}
                for nid, sc in ranked[:20]
            ],
        }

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
        "co_participation_hints": co_participation_hints,
        "results": results,
        "results_normalized": results_normalized,
    }


def top_nodes(
    analysis_output: dict[str, Any],
    algorithm: str,
    *,
    limit: int = 10,
    entity_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return uniformly ranked top nodes for any node-level centrality/metric algorithm."""
    norm = (analysis_output.get("results_normalized") or {}).get(algorithm)
    if norm and isinstance(norm.get("top_k"), list):
        items = list(norm["top_k"])[:limit]
        if entity_map:
            for it in items:
                ent = entity_map.get(it["entity_id"])
                if ent:
                    it = dict(it)
                    it["label"] = ent.get("short_name") or ent["canonical_name"]
        return [
            {
                "entity_id": it["entity_id"],
                "label": (
                    (entity_map[it["entity_id"]].get("short_name") or entity_map[it["entity_id"]]["canonical_name"])
                    if entity_map and it["entity_id"] in entity_map
                    else it.get("label", it["entity_id"])
                ),
                "score": it["score"],
            }
            for it in items
        ]
    raw = (analysis_output.get("results") or {}).get(algorithm)
    if not isinstance(raw, dict):
        return []
    pairs: list[tuple[str, float]] = []
    for nid, val in raw.items():
        num = (val.get("total_degree", val.get("degree")) if isinstance(val, dict) else val)
        if isinstance(num, (int, float)):
            pairs.append((nid, float(num)))
    pairs.sort(key=lambda kv: (-kv[1], kv[0]))
    return [
        {
            "entity_id": nid,
            "label": (
                (entity_map[nid].get("short_name") or entity_map[nid]["canonical_name"])
                if entity_map and nid in entity_map
                else nid
            ),
            "score": sc,
        }
        for nid, sc in pairs[:limit]
    ]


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
