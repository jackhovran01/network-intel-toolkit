"""Tests covering all 16 graph algorithms, layer separation, and event modeling."""

from __future__ import annotations

from network_intel_toolkit.graph_engine import expand_neighborhood, run_graph_algorithms

ALL_16_ALGOS = [
    "typed_bfs",
    "degree",
    "pagerank",
    "betweenness",
    "louvain",
    "leiden",
    "k_core",
    "articulation_points",
    "bridges",
    "burt_constraint",
    "effective_size",
    "common_neighbors",
    "adamic_adar",
    "resource_allocation",
    "jaccard",
    "temporal_delta",
]


def _sample_graph_data():
    entities = [
        {"entity_id": "A", "entity_type": "company", "canonical_name": "Alpha", "is_core": True, "resolution_status": "confirmed"},
        {"entity_id": "B", "entity_type": "company", "canonical_name": "Beta", "is_core": False, "resolution_status": "confirmed"},
        {"entity_id": "C", "entity_type": "company", "canonical_name": "Gamma", "is_core": False, "resolution_status": "confirmed"},
        {"entity_id": "D", "entity_type": "company", "canonical_name": "Delta", "is_core": False, "resolution_status": "confirmed"},
        {"entity_id": "E", "entity_type": "company", "canonical_name": "Epsilon", "is_core": False, "resolution_status": "confirmed"},
        {"entity_id": "F", "entity_type": "company", "canonical_name": "Zeta", "is_core": False, "resolution_status": "confirmed"},
    ]
    events = [
        {"event_id": "EV1", "event_type": "project", "title": "Shared Project", "event_date": "2025-05-01"}
    ]
    claims = [
        # Community 1 triangle: A-B-C
        {"claim_id": "C1", "subject_entity_id": "A", "predicate": "SUPPLIES", "object_entity_id": "B", "claim_status": "verified", "event_date": "2025-02-01", "evidence_ids": ["E1"]},
        {"claim_id": "C2", "subject_entity_id": "B", "predicate": "SUPPLIES", "object_entity_id": "C", "claim_status": "verified", "event_date": "2025-03-01", "evidence_ids": ["E1"]},
        {"claim_id": "C3", "subject_entity_id": "A", "predicate": "COLLABORATES_WITH", "object_entity_id": "C", "claim_status": "verified", "event_date": "2025-04-01", "evidence_ids": ["E1"]},
        # Single bridge C -- D
        {"claim_id": "C4", "subject_entity_id": "C", "predicate": "SUPPLIES", "object_entity_id": "D", "claim_status": "verified", "event_date": "2025-06-01", "evidence_ids": ["E1"]},
        # Community 2 triangle: D-E-F
        {"claim_id": "C5", "subject_entity_id": "D", "predicate": "SUPPLIES", "object_entity_id": "E", "claim_status": "verified", "event_date": "2025-07-01", "evidence_ids": ["E1"]},
        {"claim_id": "C6", "subject_entity_id": "E", "predicate": "SUPPLIES", "object_entity_id": "F", "claim_status": "verified", "event_date": "2025-08-01", "evidence_ids": ["E1"]},
        {"claim_id": "C7", "subject_entity_id": "D", "predicate": "SUPPLIES", "object_entity_id": "F", "claim_status": "verified", "event_date": "2025-09-01", "evidence_ids": ["E1"]},
        # Event participation (must NOT turn into direct A-E edge!)
        {"claim_id": "C8", "subject_entity_id": "A", "predicate": "PARTICIPATES_IN", "event_id": "EV1", "role": "owner", "claim_status": "verified", "event_date": "2025-05-01", "evidence_ids": ["E1"]},
        {"claim_id": "C9", "subject_entity_id": "E", "predicate": "PARTICIPATES_IN", "event_id": "EV1", "role": "contractor", "claim_status": "verified", "event_date": "2025-05-01", "evidence_ids": ["E1"]},
        # Candidate claim must be excluded from Fact Graph analysis!
        {"claim_id": "C_CAND", "subject_entity_id": "A", "predicate": "ACQUIRED", "object_entity_id": "F", "claim_status": "candidate", "event_date": "2026-01-01", "evidence_ids": ["E1"]},
        # Historical edge for temporal_delta
        {"claim_id": "C_HIST", "subject_entity_id": "B", "predicate": "OWNS", "object_entity_id": "E", "claim_status": "historical", "event_date": "2022-01-01", "valid_to": "2024-01-01", "evidence_ids": ["E1"]},
    ]
    return entities, events, claims


def test_all_16_algorithms_run_and_exclude_candidates() -> None:
    entities, events, claims = _sample_graph_data()
    out = run_graph_algorithms(
        entities=entities,
        events=events,
        claims=claims,
        algorithms=ALL_16_ALGOS,
        seed_entity_ids=["A"],
        edge_statuses=["verified"],
        direction="directed",
        time_window={"from": "2025-01-01", "to": "2025-12-31"},
    )
    for algo in ALL_16_ALGOS:
        assert algo in out["results"], f"missing algorithm result: {algo}"

    # Candidate edge A->F MUST be excluded!
    assert out["projection"]["edge_count"] == 9  # C1..C9 only
    # Link predictions are explicitly flagged as priority hints, not probabilities
    for lp_algo in ("common_neighbors", "adamic_adar", "resource_allocation", "jaccard"):
        for item in out["results"][lp_algo]:
            assert item["score_semantics"] == "priority_hint_only_not_probability"
    # Temporal delta picks up historical edge as removed
    assert ["B", "OWNS", "E"] in out["results"]["temporal_delta"]["removed_edges"]
    # Event nodes are preserved (A and E share EV1, not a collapsed edge)
    assert out["projection"]["events_modeled_as_nodes"] is True


def test_typed_projection_isolates_relation_types_and_finds_bridge() -> None:
    entities, events, claims = _sample_graph_data()
    out = run_graph_algorithms(
        entities=entities,
        events=events,
        claims=claims,
        algorithms=["articulation_points", "bridges", "betweenness"],
        projection_relation_types=["SUPPLIES", "COLLABORATES_WITH"],
        edge_statuses=["verified"],
        direction="undirected",
    )
    ap_ids = {x["entity_id"] for x in out["results"]["articulation_points"]}
    assert {"C", "D"} <= ap_ids
    bridge_pairs = {tuple(sorted((b["source"], b["target"]))) for b in out["results"]["bridges"]}
    assert ("C", "D") in bridge_pairs


def test_expand_neighborhood_respects_status_filter() -> None:
    entities, events, claims = _sample_graph_data()
    nbhd = expand_neighborhood(
        entities=entities,
        events=events,
        claims=claims,
        seed_entity_ids=["A"],
        max_hops=1,
        claim_statuses=["verified"],
    )
    edge_ids = {e["claim_id"] for e in nbhd["edges"]}
    assert "C_CAND" not in edge_ids
    assert "C_HIST" not in edge_ids
    assert "C1" in edge_ids and "C8" in edge_ids
