"""End-to-end integration test executing the full closed-loop demo pipeline."""

from __future__ import annotations

from pathlib import Path

from network_intel_toolkit import NetworkIntelToolkit
from network_intel_toolkit.cli import run_demo_workflow
from network_intel_toolkit.planner import compute_priority, evaluate_stopping_conditions
from network_intel_toolkit.schemas import validate_tool_output


def test_full_demo_workflow_satisfies_all_spec_guarantees(tmp_path: Path) -> None:
    corpus = Path(__file__).resolve().parents[1] / "examples" / "sample_corpus.json"
    summary = run_demo_workflow(corpus_path=corpus, output_dir=tmp_path)

    # Accessible vs blocked sources
    assert summary["fetched_sources"] >= 9
    assert summary["blocked_sources"] == 1

    # Syndicated PR collapses to 1 family -> stays 'supported', NOT promoted to 'verified'
    assert summary["syndicated_independent_families"] == 1
    assert summary["syndicated_claim_status"] == "supported"

    # Official clarification contradicts rumor -> 'contradicted'
    assert summary["contradicted_claim_status"] == "contradicted"

    # Homonym person Zhang Wei stays unresolved (never auto-merged)
    assert summary["homonym_resolution_status"] == "unresolved"

    # Gaps across multiple classes detected and next-round tasks planned
    assert summary["gap_counts"].get("missing_role", 0) >= 1
    assert summary["gap_counts"].get("missing_evidence", 0) >= 1
    assert summary["next_round_tasks"] >= 1

    # Candidate links remain strictly separated from Fact Graph
    assert summary["graph_summary"]["candidate_links"] >= 1
    assert summary["graph_summary"]["fact_graph_edges"] >= 1

    # Reports emitted cleanly
    md_path = tmp_path / "demo_report.md"
    json_path = tmp_path / "demo_report.json"
    assert md_path.exists() and "已核验发现" in md_path.read_text(encoding="utf-8")
    assert json_path.exists() and "candidate_links" in json_path.read_text(encoding="utf-8")


def test_idempotency_budget_and_output_schemas() -> None:
    tk = NetworkIntelToolkit(db_path=":memory:", allow_live_fetch=False)
    try:
        c = tk.call_tool(
            "create_research_case",
            {
                "core_name": "TestCo",
                "core_type": "company",
                "research_objective": "Test idempotency and budget",
                "tool_call_budget": 10,
            },
        )
        case_id = c["case_id"]
        core_id = c["data"]["core_entity_id"]

        # Commit twice with same idempotency_key
        payload = {
            "case_id": case_id,
            "entity_records": [
                {"entity_id": "ENT-B", "entity_type": "company", "canonical_name": "Beta Ltd", "resolution_status": "probable"}
            ],
            "idempotency_key": "idem-001",
        }
        r1 = tk.call_tool("commit_graph_updates", payload)
        r2 = tk.call_tool("commit_graph_updates", payload)
        assert r1["data"]["committed"]["new_entities"] == 1
        assert r2["data"]["idempotent_replay"] is True
        assert validate_tool_output("commit_graph_updates", r1) == []

        # Attempt to commit a claim without existing evidence -> rejected!
        bad_claim = tk.call_tool(
            "commit_graph_updates",
            {
                "case_id": case_id,
                "claim_records": [
                    {
                        "claim_id": "CLM-NO-EVI",
                        "subject_entity_id": core_id,
                        "predicate": "SUPPLIES",
                        "object_entity_id": "ENT-B",
                        "claim_status": "verified",
                        "evidence_ids": ["EVI-NONEXISTENT"],
                    }
                ],
                "idempotency_key": "idem-002",
            },
        )
        assert bad_claim["status"] == "partial"
        assert len(bad_claim["data"]["rejected_claims"]) == 1

        # Verify SSRF URL is blocked in fetch_source
        ssrf = tk.call_tool("fetch_source", {"case_id": case_id, "url": "http://127.0.0.1:8080/secret"})
        assert ssrf["status"] == "error"
        assert ssrf["data"]["access_status"] == "blocked"

        # Verify CSV bundle export works
        csv_rep = tk.call_tool("export_intelligence_report", {"case_id": case_id, "format": "csv_bundle"})
        assert csv_rep["status"] == "complete"
        assert "entities.csv" in csv_rep["data"]["files"]
        assert "candidate_links.csv" in csv_rep["data"]["files"]
        assert validate_tool_output("export_intelligence_report", csv_rep) == []
    finally:
        tk.close()


def test_priority_formula_and_stopping_conditions() -> None:
    score = compute_priority(
        {
            "core_relevance": 1.0,
            "bridge_value": 1.0,
            "novelty": 1.0,
            "gap_severity": 1.0,
            "temporal_signal": 1.0,
            "source_coverage_gap": 1.0,
            "verifiability": 1.0,
        },
        cost_norm=0.5,
    )
    assert score == 1.0

    stop = evaluate_stopping_conditions(
        case_record={"tool_calls_used": 10, "tool_call_budget": 100, "current_round": 3, "max_rounds": 5},
        round_metrics=[
            {"new_entities": 0, "new_verified_claims": 0, "new_events": 0},
            {"new_entities": 0, "new_verified_claims": 0, "new_events": 0},
        ],
        pending_high_priority_tasks=3,
    )
    assert stop["should_stop"] is True
    assert any("low_marginal_gain" in r for r in stop["stop_reasons"])
